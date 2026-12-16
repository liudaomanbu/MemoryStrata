# MemoryStrata

把一份记忆从 Markdown/Git 换到 SQLite，再换回来，**能否保留当时知道什么、后来改了什么，以及已经写过的操作**？这个仓库的第一项实验只回答这个问题。

例子：1 日记录渠道 A，8 日记录 C，10 日才收到一份 5 日生效的 B 的决定。查询「6 日当时知道什么」应返回 A；用补齐的资料回看 6 日，应返回 B。即使换库时丢掉了原 Git 提交历史，这两个答案也不能合并成一个。

## 复现

需要 Go 1.26+ 和 Git 2.28+。首次下载依赖需要访问 Go 模块源。使用纯 Go SQLite 驱动，不需要 SQLite 服务、命令行或 C 编译器。实验本身只操作本地合成数据，不调用模型、远程仓库或外部数据源。

```sh
go mod download
go mod verify
go test -count=1 ./...
go run ./cmd/strata-check
```

成功时退出码为 0，并显示两次往返的摘要、历史查询、操作重试和未决缺口的 `PASS` 行。任何一项不符会返回非零。默认自动清除临时目录。需要查看原始 Markdown 和数据库时，指定一个**不存在**的目录：

```sh
go run ./cmd/strata-check --out ./strata-demo
git --git-dir=./strata-demo/private-return.git rev-list --count HEAD
git --git-dir=./strata-demo/private-return.git show HEAD:scopes/launch/facts/b/r000001.md
```

第二条命令应输出 `1`：新 Git 库只有一个物理提交，但其中保留八个逻辑发布版本。重复使用同一输出目录会被拒绝，不会覆盖旧数据。演示产物不应加入源代码仓库。

## 边界

- **Go 是这次验证工具的实现语言**。历史查询、发布校验、幂等与重放是确定性的。样本中“候选、已采信、争议、撤销”是给定输入，程序不自行判断证据可信度，不选择正式公式或阈值。
- 实验同时使用真实 Git 和真实 SQLite 文件，但不是双写服务，也没有选定生产事实源。没有接入真实项目、用户会话或私人文档。
- 两个分区只是独立的合成样本。此处没有身份认证、密钥管理、授权、跨密级结算或敏感数据防护。**不要用来存真实记忆。**

[实验契约、验收结果与限制](docs/p12.md) · [可独立读取的 JSON 标准样例](testdata/late-v3.json)

## 代码入口

| 路径 | 作用 |
| --- | --- |
| `cmd/strata-check` | 一条命令运行合成数据往返验收 |
| `internal/ledger` | 与存储无关的版本、回执、历史查询和导入校验 |
| `internal/storage` | 两种独立的物理读写路径、并发与中断测试 |
| `internal/fixture` | 仅含虚构材料的固定场景 |
| `internal/experiment` | 跨存储的同一组检查 |
