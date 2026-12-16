# MemoryStrata

本地运行的可回溯记忆账本。首个预览把证据、判断和人工裁决分开，并能回答两个不同的问题：**某天实际是什么状态**，以及**当时已经知道什么**。

目前只适合合成材料或一次性测试库。它不读聊天记录、不调用模型、不上传任何内容；还没有生产权限隔离，**不要放真实记忆或凭据**。

## 一分钟运行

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

## 试查、看依据和重试

以下用 `python3` 示范；Windows 换成 `py -3`。演示保留了第 8 个版本的 `source.sqlite` 与一份真实可重放的合成请求。

```sh
python3 -m memorystrata query --db strata-demo/source.sqlite --scope launch --anchor launch.channel --valid-at 2031-03-06 --known-at 2031-03-06T10:00:00Z
python3 -m memorystrata query --db strata-demo/source.sqlite --scope launch --anchor launch.channel --valid-at 2031-03-06 --version 7
python3 -m memorystrata evidence --db strata-demo/source.sqlite --id b --revision 1
python3 -m memorystrata apply --db strata-demo/source.sqlite --from strata-demo/retry-o-3.json
python3 -m memorystrata scan --db strata-demo/source.sqlite --after 5 --through 8
```

依次可见 A、B、B 的原件定位和人工复核、第 3 版原回执（数据库不追加版本）、第 6 至 8 版的变更。删掉当前认知截止条件查询最新发布会返回 `pending`：第 102 份原件仍未消化，不能用旧值代答。

启动一份新空账本：`python3 -m memorystrata init --db new.sqlite`。用 `apply --from 请求.json` 一次提交证据、已审查判断或扫描进度。协议示例见下方。不要直接编辑 SQLite 文件；`status` 只看发布数量与收件/扫描进度。

## 试验密级和作用域

`python3 -m memorystrata isolation-demo` 用两份合成 SQLite 文件验收：越域拒绝、需要高密时不使用旧值、撤权后同一会话不能继续读、单独恢复低密不会让旧值复活。Windows 可改用 `py -3`。

这只是**可信应用内的只读演示**，没有隔离同一系统用户的文件访问。普通命令仍只供受信的本机操作员使用。[验收矩阵与明确不保障的边界](docs/isolation.md)。

## 试验 Markdown 手工更正

`python3 -m memorystrata manual demo` 用独立的合成 Git 裸库验证：先编辑草稿，再审核候选并确认。保存草稿不会直接改事实；更正会追加版本并保留原认知和原回执。Windows 可用 `py -3` 替代，另外需要 Git 2.28+。[如何自己编辑、审核、回退](docs/manual-markdown.md)。

## 离线合成可靠性实验

`python3 tools/replay_reliability.py --summary` 比较来源写对与 AI 读对的两套独立核验，不写入账本，也不选正式参数。[方法与实测覆盖](docs/reliability-replay.md)。

`python3 tools/replay_binary_odds.py --summary` 对照总体正确率相同但误报率不同的两个合成来源，演示何时可以更新二元命题赔率、何时保留未知。[反例与复测方法](docs/binary-odds-replay.md)。

`python3 tools/replay_multiclass.py --summary` 演示互斥多值融合如何保留「其他」、拒绝重叠分类及按认知时点回放更正。[合成案例](docs/multiclass-replay.md)。

## 导出、恢复和便携运行

```sh
python3 -m memorystrata export --db strata-demo/source.sqlite --out snapshot.json
python3 -m memorystrata restore --from snapshot.json --db restored.sqlite
python3 -m memorystrata demo --git
python3 -m unittest discover -s tests -v
python3 tools/build_zipapp.py dist/memorystrata.pyz
python3 dist/memorystrata.pyz demo
```

恢复只接受新路径。`demo --git` 额外要求 Git 2.28+，用真实的 Markdown/Git → SQLite → 新 Git 跑同样的输入。`git-restore`/`git-export` 方便检查物理副本；Git 只用于可选迁移，不是普通 CLI 的运行依赖。`.pyz` 是一个方便携带的源码包，**仍需要 Python**，也不是独立原生应用。

- [协议、故障模式及验证方法](docs/preview.md)
- [预览 v1 可执行契约：字段、状态、文件粒度与兼容性](docs/preview-contract-v1.md)
- [语言与兼容性对照](docs/compatibility.md)
- [Go 与 Python 使用的同一份可携带样例](memorystrata/data/late-v3.json)
- [合成分层贝叶斯小样本共享回放](docs/hierarchical-replay.md)
