# MemoryStrata · Phase 5 目标架构定稿与 Windows 真机可行性实测报告

> 本文档记录经仓库所有者于 `2026-12-24` 拍板定稿的 **MemoryStrata 单机跨 Harness 统一目标架构（对应总控 `#196`、架构专题 `#269` v4 及 [完整蓝图 v2.10.25](blueprint/architecture-blueprint-v2.10.25.md)）**，以及在 Windows 11 真机隔离环境完成的 **4 项工程可行性实测数据（100% 脱敏合成负载）** 与 **并行子任务模块边界**。

---

## 1. 架构定稿核心原则（消除术语偏差与历史断层）

1. **全机唯一记忆总库 + 唯一按需中心引擎**：
   - 单台个人设备上仅维护 **1 个统一的个人记忆总库（Personal Memory Vault，默认如 `~/.memorystrata/`，与具体代码仓库物理分离）**，平时仅按需运行 **1 个本机后台中心引擎进程（`local_engine`）**。
   - 用户设备上的不同代码项目（如 `project-a`、`project-b`）与个人领域（如 `health`、`general`）均为同一记忆总库内的不同**上下文作用域（`scope`）**，绝不为每个代码仓库分裂部署多套孤立引擎或记忆库。
   - 保持现有 **100% 明文白盒 `Markdown + Git` 裸仓**（按密级分设 `public.git`、`private.git`、`sensitive.git`、`restricted.git`）为唯一权威事实源；**不修改存储层规范、不引入静态磁盘加密改造**，也不将“防御同操作系统账号下无沙箱进程强行绕过接口直读磁盘”列为设计目标。
2. **本机内核内存管道通信（零网络端口，内置本机 C/S 协同）**：
   - 之所以采用“1 个无界面后台中心引擎 + N 个宿主极薄插件”的本机 C/S 结构，纯粹由三项物理刚需决定：
     1. 各执行外壳（Antigravity、Codex、Claude Code、`dsh`、Pi 等）分属不同操作系统进程与异构语言运行时（Python / Node.js / Rust），声明式 `Hooks` 与 `CLI` 均为短命外部子进程，无法跨进程 `import` 共享内存对象或跨调用保留会话污点水位（`taint`）与核验凭条（`pin`）；
     2. 多个外壳并存时共享同一份校验后的内存热视图（`< 1 ms` 响应，消除每次冷启动重放 Git 历史的秒级卡顿）与引擎内**单写串行提交队列**（消除并发锁冲突）；
     3. 承载脱离前台短命 Hook 生命周期的**后台异步 Dreamer 消化与空闲抽检线程**（前台收件 `< 20 ms` 即返，后台异步推理整理）。
   - 通信载体统一采用**操作系统内核内存管道**（Windows 为当前登录用户 SID 保护型 DACL 命名管道 `\\.\pipe\memorystrata-*`；macOS / Linux 为 `0700` 受控目录下的 `0600` Unix Domain Socket），承载 UTF-8 JSON Lines 字节流与本地工作区密钥首帧握手，**不监听任何 TCP/IP 网络端口**。
   - **免运维生命周期**：用户无需手工启动守护服务；任意宿主薄插件首次调用未探及活跃管道时自动在后台拉起中心引擎（空闲超时且消化队列清空后可优雅休眠退出，程序包版本变化时握手自动平滑重启）；引擎刚唤醒瞬间或异常降级时，短命读取入口可基于 `cache/` 中绑定 `published` commit OID 与 `policy` 的预物化层 1 快照兜底。
3. **零 MCP 优先，薄插件屏蔽宿主方言**：
   - 第一梯队主力宿主：**Antigravity（AGY）、Codex（CLI / Desktop）、Claude（Code CLI / Desktop）、DeepSeek Harness（`dsh`）**；第二梯队：**Pi、Orca、T3 Code**。
   - 代码扩展型宿主（`dsh` Cordis 插件、`Pi` TS 扩展）在宿主进程内直连本机命名管道 / Unix Socket；声明式编码宿主（AGY、Codex CLI、Claude Code）通过 **原生 `Hooks` + 统一映射的 `SKILL.md` + 极薄 CLI 转发器** 接入；**stdio MCP 退居无终端纯聊天桌面窗（如 Claude Desktop Chat）与受限模式的薄转发兜底**（内部同样转发至同一中心引擎，不另持第二套状态）。

---

## 2. 四层十模块全景与三大资产跨 Harness 契约

### 2.1 四层十模块划分

| 层级 | 模块划分 | 核心职责与边界 |
| :--- | :--- | :--- |
| **第 1 层：宿主接入层**<br>*(极薄插件，零账本逻辑)* | **1.1 声明式编码插件**（AGY / Codex / Claude Code）<br>**1.2 进程内扩展插件**（`dsh` / Pi / Orca & T3 编排）<br>**1.3 无终端薄 MCP 转发桥**（Desktop Chat 兜底）<br>**1.4 人类轻量控制面**（`console` 终审/勘误/恢复） | 屏蔽各宿主 Hook JSON 方言（如 AGY `camelCase` `injectSteps` vs. Codex/Claude `additionalContext`）；提取可证来源的真实用户原创输入；转发盘中查验与施工交接请求。 |
| **第 2 层：本机唯一中心引擎**<br>*(单进程多线程/异步协同)* | **2.A 会话网关与安全门卫**（`access` + `security`）<br>**2.B 热视图与混合检索引擎**（`context` + `recall`）<br>**2.C 施工断点协调器**（`tasks` + `loops` + `handoff`）<br>**2.D 单写队列与内置 Dreamer**（`journal` + `worker`） | 首次落盘前拦截认证凭据；按会话维护准入密级、污点水位与核验 `pin`；执行 §8.2 跨密级统一路由；普通低敏 `Book` 常驻内存（核对 `published` OID 未变即毫秒级复用，高敏按需单次解包即清）；单写串行更新 Git 并异步运行 Dreamer 抽取与重算。 |
| **第 3 层：本地白盒存储层**<br>*(权威源与派生缓存分离)* | **3.1 唯一权威事实源**（分密级 `*.git` + `guidance/` + `work/`）<br>**3.2 可丢弃加速缓存**（`cache/` 预物化层 1 + 检查点 + `index.sqlite`） | 权威源保留层 3 原始凭证/人类终审快照、层 2 Markdown 卡片与统一主控的规则技能；`cache/` 随时删除均可从权威源 100% 确定性重建。 |
| **第 4 层：可插拔模型推理层**<br>*(最大兼容多模型适配)* | **4.1 统一推理与向量适配器**（Provider-agnostic LLM & Embedding） | 统一兼容 OpenAI 兼容接口（DeepSeek / OpenAI / 本地 Ollama / vLLM）、Gemini、Anthropic 及本地 Embedding；严格服从模块 2.A 的密级准入矩阵。 |

### 2.2 三大资产跨 Harness 运转机制

1. **规则与技能（Rules & Skills —— 记忆总库 `guidance/` 唯一主控 + 全 Harness 自动同步映射）**：
   - **主从反转纠偏**：规则与技能由 MemoryStrata 总库 `guidance/`（分 `global/` 与 `scopes/<scope>/`，遵循开放规范 `AGENTS.md` 与 `skills/<name>/SKILL.md`）作为**唯一权威源**统一管理。
   - **统一命令生命周期**：通过 `memorystrata skill add/remove/list` 与 `memorystrata rule ...` 在总库一次增删改，**所有已绑定 Harness 自动同步生效**，不再手工维护多份宿主副本。
   - **零拷贝映射机制**：
     - **技能目录**：支持声明式清单路径的宿主（如 Antigravity `~/.gemini/config/skills.json` 与 `.agents/skills.json`）直接写入 `entries.path` 指向总库 `guidance/.../skills`，并利用原生 `exclude` 字段前置阻断当前已核模型不需要的“能力补足型技能”；扫描固定目录的宿主（如 Codex、Claude Code）使用目录级链接（Windows 采用免管理员特权的目录联接 `mklink /J`，macOS/Linux 采用目录软链）指回总库技能目录；进程内插件（`dsh`、Pi）直读总库同一目录。
     - **规则文件**：包含“会话指令冲突裁决优先级（用户当下输入 > 会话临时覆盖 > 任务临时覆盖 > 持久记忆与常规规则）”在内的基础行为规范统一置于总库 `AGENTS.md`，支持 `@` 引入语法的宿主（Antigravity `@[label](path)`、Claude Code `@path`）通过单行 `@` 引用加载，其余宿主通过受控目录联接/插件规则目录映射加载，**不再在每次 `SessionStart` 动态文本中重复拼接规则与技能全文**。
2. **持久记忆层 1（常驻引导切片 —— 原生开场直注 + 四重容量约束 + 方式 A 顺手确权）**：
   - **开场直注正文**：`SessionStart`（含 Codex/Claude `source="compact"` 压缩重入）直接将裁剪好的纯粹层 1 动态记忆正文（核心现行状态、未决争议警示、1–3 件紧要活跃宏观事务路标、以及最多 1–2 行通道 1 待核线索）注入宿主原生系统上下文槽位，消除“只注入提示语、靠模型自觉再调一次 `memory_start`”的首轮摩擦。
   - **四重体量控制约束**：
     1. **最大行数 × 字节预算双硬上限**（可配置参数，工程默认初值建议 `120 行 / 8192 字节`，在 R0/R1 真实工程评测中校准，取代早期合成测试过窄的 `8 行 / 4096 字节`）；
     2. **三级严格装填顺位**：第一顺位必保留未决争议警示（`disputed`）与常青锁定项（`Pinned`）→ 第二顺位装填 `1–3` 件紧要活跃父事务（`awaiting_evidence > active > planned`；`exploring` 与 `paused` 不进层 1）→ 第三顺位按读侧热度分降序装填普通现行状态与 1–2 行顺手待核线索；
     3. **读侧热度负指数半衰期与拥挤度自适应换出**（仅真实采用或用户提及计入唤醒）；
     4. **禁截断警示断路器**（预算放不下附带警示或限制条件时整条撤出，严禁截尾留半截结论）。
   - **通道 1 顺手核实（方式 A）**：后台抽取中未达自动转正阈值或存在温和张力的候选，在层 1 末尾附 1–2 行极简线索，仅当用户聊到相关模块/话题时由 AI 顺口确认一句即可闭环，配合注意力预算硬上限与连续忽略疲劳降频。
3. **持久记忆层 2/3 与自然语言智能闭环**：
   - **无感纯净收件**：仅在显式 `plugin install` 绑定的项目作用域内，从宿主原生用户输入事件（如 AGY `PreInvocation(invocationNum==0).lastUserInput`、Codex/Claude `UserPromptSubmit.prompt`、`dsh` 用户消息事件）采集**真实用户原创输入**（工具回显、报错堆栈、网页正文、模型复述一律不入用户决定）；首次落盘前（含队列/日志/重试缓冲）执行 `security.py` 凭据拦截；严格分离**采集静音、工作区全局暂停、撤权、施工暂停**四种状态。
   - **Anchor 路由软引导抽取**：解开无 `targets` 时要求原文字面出现 `dotted.key` 的限制——内置 Dreamer 调模型时传入当前作用域既有 Anchor 摘要目录，支持归并更新既有键或按命名规范提议新语义化 `domain.topic` 候选键，强制校验 `fragment` 为层 3 原文精确连续子串；当场拍板的现行规则/决策默认取会话入库日为 `valid_from`，仅追述模糊历史时点标 `unknown` 待核。
   - **SQLite 派生混合语义召回**：对接 `recall.py` 既有 `LocalSemanticBackend` / `SemanticIndex` 契约，在可丢弃 `cache/` SQLite 中存储带 `model / dims / pooling / source_version` 身份头的向量索引，与词法/2-gram 结果执行 RRF 融合；模型不匹配或未配置向量端点时零报错平滑退化为纯词法检索。
4. **工作记忆与 Worktree 绑定契约**：
   - **Worktree 选项 B**：默认仅授权选定 Worktree；允许安装时显式勾选“信任同一已核验 `git-common-dir` 下的本机标准 Worktree”（运行时交叉核验规范 `realpath`、`git-common-dir` 与 Git 官方 worktree 登记表，异常或远端环境一律失败关闭）。
   - **轮次与代次隔离**：Worktree 仅定位项目 `scope`，绝不当作 `task_id`；施工交接 `handoff` 读写必须同时核对 **施工轮次 ID + 预期任务代次（`expected_generation`）+ 断点版本（`previous`）**，本轮结案沉淀长期规律入层 2 后彻底删除 5 字段工作草稿。

---

## 3. Windows 11 真机四项架构可行性实测报告（脱敏合成基准）

> **测试环境**：Windows 11 (`10.0.26300` AMD64) · CPython `3.13.15` · `git version 2.55.0.windows.5` · Node.js `v24.22.3`。全部实验均在临时隔离目录使用 100% 虚构合成数据完成，不含任何真实业务文本或私人路径。

### 3.1 实验 F1：Windows 非提权环境下规则与技能跨 Harness 零拷贝映射实测

| 验证项 | Windows 11 实测结果 | 架构与工程裁决 |
| :--- | :---: | :--- |
| 免管理员创建目录联接（`mklink /J`）挂载 `guidance/.../skills` | **PASS** | Windows 普通用户无需管理员提权即可将 `.codex/skills` / `.claude/skills` 联接至总库权威技能目录。 |
| 总库动态新增 / 删除技能目录后下游可见性 | **PASS（0 ms 实时同步）** | 在总库 `guidance/` 增删技能文件夹，所有联接宿主与 `skills.json` 挂载宿主立即同步，零副本漂移。 |
| 卸载移除目录联接（`os.rmdir`）对权威源安全性 | **PASS（源目录完好）** | 卸载插件仅移除宿主侧联接点，总库技能原件零损毁。 |
| 单文件硬链接（`os.link`）遭遇原子写替换（`os.replace`） | **FAIL（实测必然断链）** | 原子写新临时文件再 `os.replace` 会更换文件句柄/inode，导致旧硬链接停留在旧版本；**严禁采用单文件硬链接同步 `AGENTS.md`**，统一采用目录级联接/清单路径或 `@` 语法引入。 |
| `skills_open.OpenGuidance` 对真实总库目录 vs. 重解析点目录 | **PASS（符合预期）** | `OpenGuidance` 直读总库真实目录 `guidance/` 正常通过句柄校验并完成 `capability` 技能模型过滤；指向重解析点则按安全设计拒绝。**锁定原则：中心引擎永远直读 `guidance/` 真实目录，下游宿主单向挂载该目录。** |

### 3.2 实验 F2：纯标准库当前用户 SID DACL 命名管道与 Python / Node.js 跨语言并发实测

通过纯 Python 标准库 `ctypes` 调用 Win32 `OpenProcessToken` → `GetTokenInformation(TokenUser)` → `ConvertStringSecurityDescriptorToSecurityDescriptorW("D:P(A;;GA;;;<CurrentUserSID>)")` → `CreateNamedPipeW`（开启 `PIPE_REJECT_REMOTE_CLIENTS = 0x08` 与首实例 `FILE_FLAG_FIRST_PIPE_INSTANCE = 0x00080000`）：

| 测试指标 | 样本数 | 实测结果（P50 / P95 / Max） | 结论与捕获的 Win32 边界规范 |
| :--- | ---: | :--- | :--- |
| 首实例防抢占（第二进程尝试以 `FIRST_PIPE_INSTANCE` 绑同名管道） | 1 | **100% 阻断（`PermissionError`）** | 防止同机低权或异常实例抢占管道名。 |
| 错误握手密钥拒绝 | 1 | **100% 拒绝（`status=denied`）** | 管道层 SID DACL + 协议层工作区随机密钥双保险。 |
| Python 长连流式 JSONL 往返延迟 | 200 | **`0.03 ms` / `0.07 ms` / `0.48 ms`** | 内核内存拷贝极快，开销可忽略。 |
| **Node.js `net.createConnection` → Python 引擎跨语言 JSONL 往返** | 200 | **`0.02 ms` / `0.06 ms` / `0.47 ms`** | 证实 `dsh`（Cordis）/ `Pi`（TS）插件无需任何第三方库即可原生直连 Python 中心引擎。 |
| Python 短连接（含每次 `open` 管道 + 请求 + 读回 + `close`） | 50 | **`0.30 ms` / `0.43 ms` / `0.55 ms`** | 短命 CLI / Hook 连入已热引擎的纯 IPC 成本不足 `0.5 ms`。 |
| **8 线程 × 50 次 = 400 次高并发突发短连接压测** | 400 | **`0 错误`（总耗时 `81.91 ms`，均值 `0.20 ms`/次）** | 实测锁定两条必守 Win32 工程规范（见下）。 |

> **实测捕获并验证的两条 Windows 命名管道必守工程铁律**（已写入子任务验收标准）：
> 1. **禁止写完单帧立即单边 `DisconnectNamedPipe`**：服务端写回响应后若在客户端读空缓冲区前立即调用 `DisconnectNamedPipe`，Windows 内核会丢弃未读字节并令客户端 `readline()` 抛出 `OSError: [Errno 22] Invalid argument`；服务端必须保持帧循环至客户端主动关闭（EOF）或显式 `FlushFileBuffers`。
> 2. **预建多实例监听池 + 客户端 `ERROR_PIPE_BUSY (231)` 微退避重试**：单监听实例在微秒级并发突发下会在创建下一实例间隙触发 `WinError 231`；服务端预建 4–8 个监听实例池、客户端对 `WinError 231/2` 做 `1 ms` 有界重试（或 `WaitNamedPipeW`），实测 400 次并发突发 **0 失败**。

### 3.3 实验 F3：Windows 11 真机四路径端到端延迟分解对比

在同一台 Windows 11 真机上（空 Python 解释器 `python -I -c "pass"` 冷启动基线：**P50 `14.54 ms` / P95 `17.13 ms`**），对完全相同的合成 `Markdown + Git` 账本实测 4 条路径（另有官方 `tools/measure_project.py` 500 原件 / 1,004 事件基线：Windows 下现状热进程复用因每次仍拉起 `git.exe archive` 校验 3.11 MB tar 包，单次读取中位数达 **`309.74 ms` / P95 `346.13 ms`**，显著慢于 Linux 的 `90.55 ms`）：

| 运行路径 | 64 字段 / 192 事件<br>P50 / P95 (ms) | 256 字段 / 768 事件<br>P50 / P95 (ms) | 相较现状 256 字段冷 CLI 提速比与工程解读 |
| :--- | ---: | ---: | :--- |
| **路径 1（现状冷 CLI `pyz project send`）**：`start` | `624.48` / `652.02` | **`1,537.23` / `1,549.84`** | `1.0x`（基线：已超过 1.5 秒，明显阻塞会话开场体感） |
| **路径 1（现状冷 CLI `pyz project send`）**：`recall` | `443.69` / `461.10` | **`1,026.00` / `1,029.50`** | `1.0x`（基线：超过 1 秒卡顿红线） |
| **路径 2（现状同进程热 `Broker`，仍调 `git.exe archive`）**：`start` | `302.29` / `311.52` | **`883.60` / `897.87`** | `1.7x`（**关键发现**：在 Windows 上即便进程常驻，每次拉起 `git.exe` 导出整库 tar 仍耗近 `0.9s`！） |
| **路径 2（现状同进程热 `Broker`，仍调 `git.exe archive`）**：`recall` | `141.13` / `146.05` | **`384.49` / `388.10`** | `2.7x`（随账本增长线性恶化） |
| **路径 3a（预物化层 1 快照 + `published` OID 进程内校验）** | `0.15` / `1.56` | **`0.15` / `1.54`** | $O(1)$ 恒定耗时，不随历史事件数增长 |
| **路径 3b（引擎休眠时：短命 Hook 子进程直读预物化层 1 快照）** | `31.25` / `35.81` | **`31.20` / `38.96`** | **`49.3x` 提速**（引擎未起时兜底仅 `~31 ms`，完全无感） |
| **路径 4a（目标常态：长连插件经命名管道查中心引擎内存热视图）** | `0.65` / `0.87` | **`0.69` / `0.79`** | **`1,487x` 提速**（去除无变更时重复 `git.exe archive`，亚毫秒返回） |
| **路径 4b（目标常态：短命 Hook 子进程经命名管道调中心引擎）** | `15.43` / `21.09` | **`15.64` / `21.31`** | **`98.3x` 提速**（仅 `14.5 ms` Python 空启动 + `1.1 ms` 管道与热内存查询） |

**实测结论**：Windows 真机数据清晰证明——单靠“保持进程不退出”若不消除热读路径中无变更时反复派生 `git.exe archive` 子进程（路径 2 仍需 `883 ms`），依然会卡顿；而采用**「中心引擎内存热视图（`published` 引用与策略未变时直接复用，写提交时同步刷新）+ 命名管道 IPC + `cache/` 预物化快照兜底」**（路径 4 + 路径 3），可将开场 Hook 稳定压至 **`15–31 ms`**、盘中查询压至 **`< 1 ms`**。

### 3.4 实验 F4：多宿主原生 Hook 方言隔离实测

- 实测确认 Antigravity `hooks.json` 严格遵循 protojson `camelCase` Schema（`SessionStart` 必须输出 `{"injectSteps": [{"systemMessage": {"systemMessage": "..."}}]}`，若混入 Codex/Claude 的 `additionalContext` 顶层键将直接触发反序列化失败并被宿主丢弃）；同时 `PreInvocation` 在单轮工具循环中会以 `invocationNum = 0, 1, 2...` 多次触发，插件收件必须严格门控 `invocationNum == 0` 且排除子代理字段。
- Codex 与 Claude Code `SessionStart` 统一消费 `{"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "..."}}`。
- 由此验证「中心引擎输出宿主中立的层 1 结构化数据，由各宿主薄适配器执行最后一跳方言渲染与事件去抖」完全必要且可行。

---

## 4. 现有代码库与蓝图一致性审计清单（已识别偏差与收敛安排）

| 编号 | 现有模块位置 | 审计发现的蓝图偏差 | 收敛处置安排 |
| :--- | :--- | :--- | :--- |
| **D1** | `context.py` / `skills_open.py` | `startup()` 将 `AGENTS.md` 全文与技能目录同动态记忆混入同一 `lines=8, budget=4096` 预算桶，导致稍长规则直接触发 `budget_exceeded`；且缺少以总库 `guidance/` 为主源的跨宿主映射管理。 | Phase 5 新增 `guidance/` 统一主控与跨宿主链接同步模块；层 1 动态注入剥离规则技能全文，双上限参数化（初值 `120 行 / 8 KB`）。 |
| **D2** | `access.py` | 热进程命中 `_verified` 时仍每次派生 `git rev-parse` + `git archive` 读取全量 tar 字节，Windows 下 256–500 原件仍耗 `310–884 ms`。 | 在中心引擎与预物化缓存层引入基于权威单写通道 + `refs/heads/published` OID / 策略代次的快速热复用与写穿刷新，异常或外部变更时回退完整归档校验。 |
| **D3** | `worker.py` | 无预设 `targets` 时强制要求用户原话字面包含 `dotted.key` 与显式 `YYYY-MM-DD`，导致真实自然语言对话抽取率接近 0。 | Phase 5 新增自然语言软引导抽取协议（传入作用域既有 Anchor 目录路由归并或提议新 `domain.topic` 候选键 + 强制原文连续子串校验 + 当日现行决策默认 `valid_from` 取会话日）。 |
| **D4** | `recall.py` / `client.py` | `recall.py` 已定义 `LocalSemanticBackend` 与 `_rrf` 融合接口，但 `client.py` 未接入任何本地 SQLite 向量索引与可插拔 Embedding 后端。 | Phase 5 独立落地 `cache/` SQLite 向量后端与多模型兼容 Embedding 适配器，无缝插入 `SemanticIndex`。 |
| **D5** | `workspace.py` | `handoff()` 写回仅比对 `previous` 版本号，未接收并强制核对 `expected_generation`（任务结案重开新代次且尚无首条断点时存在迟到旧请求误写窗口）。 | Phase 5 在施工断点协调与 Worktree 绑定契约中补齐 `expected_generation` 原子比对。 |
| **D6** | `synthesis.py` / `journal.py` | ① `synthesis.py` 仅允许单 `private` 分区工作区且将综合页 `body` 锁死为引用片段的 JSON 数组转储，禁止人类可读 Markdown 综述正文与模型按需只读查阅；② `journal.py` `_project()` 生成层 2 记录时顶层 `rec["kind"]` 固定写 `"state"`（具体类型仅存于 `extensions.project`）。 | 列入架构一致性纠偏项（其中 `synthesis.py` 放开受控 Markdown 综述正文与多分区只读兼容由仓库所有者确认后排入后续修正单）。 |

---

## 5. Phase 5 零文件重叠并行拆单架构（Wave 1 并行底座 → Wave 2 薄接线）

为确保在 Phase 4 尾单（`#261`、`#262`、`#264`、`#265`）收口期间及后续多 Agent 并发开发中实现 **100% 独占文件零重叠**，Phase 5 拆分为两个波次：

### Wave 1：6 个完全解耦、零文件重叠的独立核心组件（可立即并行开发）
> 全部采用独立新模块 + 独立单测 + 独立说明文档（仅按协作协议允许在 `tools/build_zipapp.py` 的 `MODULES` 各自追加本模块单行名称），**不触碰任何在途 Phase 4 文件或高危红线文件**：

1. **`P5-1` · 总库 `guidance/` 规则与技能统一主控及跨 Harness 零拷贝映射引擎**（`memorystrata/guidance_sync.py`）：统一管理 `global` 与分 `scope` 的 `AGENTS.md` / `skills/<name>/SKILL.md`（`add / remove / list / sync / unlink`），实现 AGY `skills.json`（含 `exclude` 模型适配过滤）、Windows `mklink /J` / Unix 软链及 `@` 规则引入的安全映射与冲突检测。
2. **`P5-2` · 三平台本机内核内存管道 IPC 传输层**（`memorystrata/local_ipc.py`）：纯标准库实现 Windows 当前用户 SID 保护型 DACL + `PIPE_REJECT_REMOTE_CLIENTS` + 首实例防抢占 + 预建连接池 + 缓冲排空规范的 Named Pipe，以及 macOS/Linux `0700` 目录 `0600` Unix Domain Socket + 对端 UID 核验 + 工作区密钥首帧握手与 JSONL 帧收发。
3. **`P5-3` · 层 1 预物化快照、增量检查点与纯动态切片渲染器**（`memorystrata/layer1_cache.py`）：剥离规则技能全文后的层 1 切片格式化器（含双上限 `120行/8KB` 可配置参数、三级顺位、禁截断警示断路器、1–2 行通道 1 方式 A 待核线索）及绑定 `(published_oid, policy, context_epoch)` 的 `cache/` 原子物化与快速校验器。
4. **`P5-4` · Worktree 绑定核验（选项 B）与施工轮次代次保护模块**（`memorystrata/worktree_bind.py`）：规范 `realpath` + `git-common-dir` + `git worktree list --porcelain` 交叉核验（支持默认逐树授权与显式同仓标准 Worktree 信任，异常/远端失败关闭）及带 `expected_generation` 的施工轮次绑定状态机。
5. **`P5-5` · 可插拔多模型推理与 SQLite 派生语义向量混合检索后端**（`memorystrata/semantic_sqlite.py`）：实现 `recall.py` 的 `LocalSemanticBackend` / `SemanticView` 协议（`cache/` SQLite 向量存储 + `SemanticHeader` 身份头自检 + 余弦检索 + OpenAI 兼容 / Gemini / Ollama 可插拔 Embedding 与 LLM 端点客户端，受密级准入列表硬约束，不可用时无感退回词法）。
6. **`P5-6` · 四大主力宿主（AGY / Codex / Claude / `dsh`）原生插件包生成器与方言转换器**（`memorystrata/harness_plugins.py`）：宿主原生插件清单、Hook 输入去抖与原创用户文本提取器（AGY `PreInvocation(invocationNum==0)` / `SessionStart.injectSteps`、Codex & Claude `SessionStart` / `UserPromptSubmit`、`dsh` Cordis & `Pi` 扩展桥接模板）、安装/升级预览与安全卸载器（旧前缀模式升级绝不静默开启自动采集）。

### Wave 2：中心引擎总装接线与真机双宿主验收（待 Phase 4 尾单与 Wave 1 合入后解锁）
- **`P5-7` · 本机唯一中心引擎（`local_engine.py`）总装与 CLI `plugin` / `skill` / `rule` 命令接线**：串联 `P5-1`～`P5-6`、内置单写队列与自然语言 Anchor 路由 Dreamer 异步线程，完成按需自动拉起与空闲休眠闭环。
- **`P5-8` · 跨 Harness 双宿主真机合成回合联调与 `P5-0` 三平台性能门禁验收**。
