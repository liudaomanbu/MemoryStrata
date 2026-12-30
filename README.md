# MemoryStrata

本地项目记忆系统。把原文、候选判断、正式结论与人工裁决分开；既能查某天的实际状态，也能按当时已知的信息回看。可以由外部项目读写独立的记忆账本，不需要让它修改业务仓库。

架构与开发边界：[架构总纲](docs/architecture.md) · [协作与架构护栏](AGENTS.md)。

## 先从这里开始

**[项目读写试用指南：安装、接入 Agent、人工确认、更正和回滚](docs/project-trial.md)**。普通本地试用需要 Python 3.11+ 和 Git 2.28+，无须 pip 或模型密钥。当前项目正式账本是 **Markdown + Git**。SQLite 可作为可丢弃的查询索引；已存在的旧版独立 SQLite 库需单独迁移，不能当索引删除。

可选的 [AI 独立个体意识舱（persona）](docs/persona.md) 已提供本地白盒 Markdown + Git 可插拔个体舱与用户显式挂载策略（默认关闭），保持对客观底座的单向隔离、不扩大访问权；#332 已补齐受限挂载的密级元数据先验核对，#379 已合入带前驱 `after` 的统一个体事件格式；#340/#341 普通导航的独立个体舱元数据不等于正文注入或真实宿主采用。

### Phase 5 已合入组件与当前边界

截至 Wave 1（#310），底座模块已纳入核心便携包。以下是组件级契约说明，不是自动安装或正式业务部署教程：

- [本机 IPC 传输](docs/local-ipc.md) 和 [Worktree 定位/施工代次](docs/worktree-bind.md)：传输配对与目录识别均不能代替真实会话、作用域和 task 授权。#318 已有原协议及普通 CLI 的显式代次交接阶段件，Worktree 联结门卫仍拒绝，真实生命周期接线未完成。
- [统一规则与技能源](docs/guidance-sync.md) 和 [受控双布局读取](docs/rules-and-skills.md)：前者为明确选择的总库映射底座；后者已合入显式 canonical 读取，继续保留旧 `.agents/skills` 默认，不自动安装、复制或扩权。
- [层 1 动态切片与不可采信快照](docs/layer1-cache.md)、[可选 SQLite 语义索引](docs/semantic-sqlite.md)：缓存、索引均不替代 Markdown + Git 权威原件、当前授权和采信前核验，#388 已有保持实际归档核验的读路径优化及合成测量，不外推为真实宿主热读或生产性能保证。
- [原生宿主方言与插件预览](docs/native-plugins.md)：提供受信本机组件，不意味着 Codex、Antigravity、Claude Code、dsh 或 Pi 的真实安装、原生钩子及自动收件均已验收。
- 后续已合入的阶段件见 [Anchor 候选抽取（源码仓指南）](docs/anchor-extraction.md)、[中心引擎调度核心](docs/local-engine.md)、[会话级压缩](docs/project-hooks.md)；#301 的同域工作记忆与设备节点仍不等于多终端自动同步。#321（#307）已合入 Client.close() 退役防御：线程释放失败仍尝试 Broker 撤销，未确认清理不宣称停机成功。#339 已合入 [单库中心服务（源码仓指南）](docs/engine-service.md)；真实多宿主接线、系统级生命周期及业务验收仍须分层，物理负向与性能缺口应对照[架构总纲](docs/architecture.md)核对。

- #322、#340 的[顶层 CLI 指南（源码仓）](docs/engine-cli.md)已覆盖普通规则技能、预览、精确受管插件安装/登记和固定绑定 Hook 接中心服务；#341 的[三方言进程内合成总装（源码仓）](docs/engine-e2e-acceptance.md)不证明外部品牌宿主已加载。#311/#320 已收口开发子单；原未绑定 Hook 仍不注入或收件，AGY 无可信轮次 ID 时需手动处理；真实物理映射、跨进程运行、安全边界、品牌宿主自动采集与 #88 真实业务验收仍独立。

通过 `tools/build_zipapp.py --bundle` 构建的便携包附有上述 Wave 1 用户专题及相关文档；包内 README 来自项目试用指南。当前便携程序包含 53 个已登记模块，随包 27 份指南；三处密级根规范导航为固定提交的公开链接，需联网查看。新增 engine-cli.md 相对链接指向本轮不随包分发的 Phase 5 架构文档，暂保留为源码仓指南，不新增悬空包内链接。源码仓架构、开发/治理、历史文档并不全部随包分发，真实宿主操作先核准环境和当前授权。

### 本地试用

从干净、可信的源码根目录执行，Windows 将 `python3` 换为 `py -3`。程序和工作区都必须使用新路径。

~~~sh
python3 -I tools/build_zipapp.py memorystrata.pyz
python3 -I tools/accept_project.py --program memorystrata.pyz
python3 -I memorystrata.pyz project init --home "$HOME/strata-test" --scope example
python3 -I memorystrata.pyz project console --home "$HOME/strata-test" --scope example
~~~

控制台 2 可直接提交原件与候选，1 审阅，3 查历史和撤回，8 停用。另开终端运行 `python3 -I memorystrata.pyz project connect --home "$HOME/strata-test" --scope example --format codex` 可生成只含普通客户端的本机配置，省略最后两项则是通用 JSON。不会自动改项目或读取历史。见[接口](docs/project-api.md)、[后台处理](docs/worker.md)、[可选钩子](docs/project-hooks.md)、[可信度校准](docs/calibration.md)。无实测依据时先留候选，不编造概率或自动采信门槛。

**可查不等于可照做。** 遇到待核实的变更，默认读取和召回不会返回旧值或使用凭据；可明确查询历史，但不能把它当作当前事实执行。当前已核准的值使用前仍需 `memory_check`。用 [问题模式](docs/recall.md) 寻找线索，先核对对象、适用条件和日期，再用具体键重读和复验。启动概览并非全部记忆。

**试用边界**：普通桌面只用已获准的低风险资料。应用内权限不能隔离有底层读写权的账号。不要输入真实密钥或把管理终端交给 Agent。高密工作另需验证环境。见[访问边界](docs/access.md)、[备份与恢复](docs/recovery.md)。

## 底层操作与旧版试验

以下用于检查存储协议和迁移，不是日常接入步骤。不要把底层命令用于修改已初始化的项目工作区。

### 默认账本：Markdown + Git

普通操作员命令默认使用 **Python 3.11+ 和 Git 2.28+**；不需要 SQLite、pip、服务器或网络。每个分区只有一个发布引用。以下用仓库外的新私有目录，不能指向项目源码库；Windows 将 `python3` 换成 `py -3`，将路径换成自己的新目录。省略 `--repo` 时使用用户目录下的 `.memorystrata.git`，不会在当前位置搜寻并猜测旧库。

```sh
python3 -m memorystrata init --repo ~/example-memory.git
python3 -m memorystrata status --repo ~/example-memory.git
git --git-dir="$HOME/example-memory.git" ls-tree -r --name-only published
```

`apply/query/evidence/scan/export/restore` 都接受同样的 `--repo`。这是**受信任操作员**接口，不能将原始写权限交给模型。示例数据可从内置快照装入另一个新库：

```sh
python3 -m memorystrata restore --repo ~/example-history.git --from memorystrata/data/late-v3.json
python3 -m memorystrata query --repo ~/example-history.git --scope launch --anchor launch.channel --valid-at 2031-03-06
```

**旧库迁移**：先停止旧库写入，保留备份，再用 `python3 -m memorystrata migrate --from-db old.sqlite --repo ~/migrated.git`。校验后改用新库，不要继续向旧库提交。旧 SQLite 是原来的数据源，不能当缓存删掉。不会静默迁移、双写或从丢失的 Git 库回退。详见[发布、重试和恢复](docs/authority.md)。

### 旧版合成夹具

需要有标准库 `sqlite3` 的 Python 3.11 或更高版本。普通演示不需要 Git、pip、数据库服务器或网络。下载仓库 ZIP 并解压，或克隆到本地后，在仓库目录运行：

```powershell
# Windows（使用 Python Launcher；若没有 py，改用已安装的 python）
py -3 -m memorystrata doctor
py -3 -m memorystrata demo --out strata-demo
```

```sh
# macOS / Linux
python3 -m memorystrata doctor
python3 -m memorystrata demo --out strata-demo
```

`strata-demo` 必须不存在。省略 `--out` 就使用并清理临时目录。看到 `day_6_known_then: A` 和 `day_6_read_later: B` 意味着迟到原件没有抹掉旧认知；另外可看到勘误、争议、到达缺口和去重回执。输出均为 JSON。

### 试查、看依据和重试

以下用 `python3` 示范；Windows 换成 `py -3`。演示保留了第 8 个版本的 `source.sqlite` 与一份真实可重放的合成请求。

```sh
python3 -m memorystrata query --db strata-demo/source.sqlite --scope launch --anchor launch.channel --valid-at 2031-03-06 --known-at 2031-03-06T10:00:00Z
python3 -m memorystrata query --db strata-demo/source.sqlite --scope launch --anchor launch.channel --valid-at 2031-03-06 --version 7
python3 -m memorystrata evidence --db strata-demo/source.sqlite --id b --revision 1
python3 -m memorystrata apply --db strata-demo/source.sqlite --from strata-demo/retry-o-3.json
python3 -m memorystrata scan --db strata-demo/source.sqlite --after 5 --through 8
```

依次可见 A、B、B 的原件定位和人工复核、第 3 版原回执（数据库不追加版本）、第 6 至 8 版的变更。删掉当前认知截止条件查询最新发布会返回 `pending`：第 102 份原件仍未消化，不能用旧值代答。

显式启动一份旧格式的测试账本：`python3 -m memorystrata init --db new.sqlite`。用 `apply --from 请求.json` 一次提交证据、已审查判断或扫描进度。协议示例见下方。不要直接编辑 SQLite 文件；`status` 只看发布数量与收件/扫描进度。

### 试验密级和作用域

`python3 -m memorystrata isolation-demo` 用两份合成 SQLite 文件验收：越域拒绝、需要高密时不使用旧值、撤权后同一会话不能继续读、单独恢复低密不会让旧值复活。Windows 可改用 `py -3`。

这只是**可信应用内的只读演示**，没有隔离同一系统用户的文件访问。普通命令仍只供受信的本机操作员使用。[验收矩阵与明确不保障的边界](docs/isolation.md)。

### 试验 Markdown 手工更正

`python3 -m memorystrata manual demo` 用独立的合成 Git 裸库验证：先编辑草稿，再审核候选并确认。保存草稿不会直接改事实；更正会追加版本并保留原认知和原回执。Windows 可用 `py -3` 替代，另外需要 Git 2.28+。[如何自己编辑、审核、回退](docs/manual-markdown.md)。

### 离线合成可靠性实验

`python3 tools/replay_reliability.py --summary` 比较来源写对与 AI 读对的两套独立核验，不写入账本，也不选正式参数。[方法与实测覆盖](docs/reliability-replay.md)。

`python3 tools/replay_binary_odds.py --summary` 对照总体正确率相同但误报率不同的两个合成来源，演示何时可以更新二元命题赔率、何时保留未知。[反例与复测方法](docs/binary-odds-replay.md)。

`python3 tools/replay_multiclass.py --summary` 演示互斥多值融合如何保留「其他」、拒绝重叠分类及按认知时点回放更正。[合成案例](docs/multiclass-replay.md)。

### 导出、恢复和便携运行

```sh
python3 -m memorystrata export --db strata-demo/source.sqlite --out snapshot.json
python3 -m memorystrata restore --from snapshot.json --db restored.sqlite
python3 -m memorystrata demo --git
python3 -m unittest discover -s tests -v
python3 tools/build_zipapp.py dist/memorystrata.pyz
python3 dist/memorystrata.pyz demo
```

恢复只接受新路径。`demo --git` 额外要求 Git 2.28+，用真实的 Markdown/Git → SQLite → 新 Git 跑同样的输入。`git-restore`/`git-export` 方便检查物理副本；Git 是默认账本的必需组件，只有旧版纯 SQLite 夹具可以不装 Git。`.pyz` 是一个方便携带的源码包，**仍需要 Python**，也不是独立原生应用。

- [协议、故障模式及验证方法](docs/preview.md)
- [预览 v1 可执行契约：字段、状态、文件粒度与兼容性](docs/preview-contract-v1.md)
- [语言与兼容性对照](docs/compatibility.md)
- [Go 与 Python 使用的同一份可携带样例](memorystrata/data/late-v3.json)
- [合成分层贝叶斯小样本共享回放](docs/hierarchical-replay.md)

## 开发者合成验收

[本机合成边界验收](docs/synthetic-acceptance.md)：用实际本机进程或受控合成输入检查中断恢复、授权失效和向量候选隔离。
