# Phase 5 跨 Harness 验收（普通合成阶段）

关联 [#313](https://github.com/liudaomanbu/MemoryStrata/issues/313) /
[#269](https://github.com/liudaomanbu/MemoryStrata/issues/269) /
[#196](https://github.com/liudaomanbu/MemoryStrata/issues/196)。
依据 [Phase 5 架构](phase5-architecture.md) F1–F4、P5-8 与已合入阶段契约，
依据 [#313 阶段收窄裁定](https://github.com/liudaomanbu/MemoryStrata/issues/313#issuecomment-8084648178)，
本次是**普通合成子集**，不是完整跨宿主、安全和物理门禁验收，
也不是原生插件安装/真实用户接入的许诺。尚未完成的矩阵不计通过或跳过。

## 运行

需要项目既有 Python 3.11+ 和 Git。脚本仅创建并清理自身独立临时总库，
使用虚构所有者输入、新的普通单一 private scope、规范普通目录与本地确定性编码器；
不接受已有 Vault 或真实宿主路径参数、不读取用户对话，不安装宿主、不访问网络。
无新依赖。

```sh
python -m memorystrata doctor
python -I tools/accept_phase5_harnesses.py
python -m unittest tests.test_phase5_cross_harness_e2e -v
python -I tools/build_zipapp.py dist/memorystrata.pyz
python -I tools/accept_phase5_harnesses.py --program dist/memorystrata.pyz --samples 5
```

如需对实际 ZIPAPP 做包外验证，可将本验收脚本与已构建的 `memorystrata.pyz` 复制至
没有仓库源码的独立临时目录，在那里执行 `python -I accept_phase5_harnesses.py --program memorystrata.pyz`。
包模式导入真实指定 pyz，并核实实际导入来源，若不一致失败，不能默默回退同名源码。
单测会实际构建 pyz 并在仓库外以此方式执行，不重实现产品接口。
本任务不改变构建器支持文件/模块清单或工作流，验收脚本和本文档保留于源码仓；不能假定已被打进发布包。
其他标准 CI、项目试接入或安全验收是独立门禁；本命令不是它们的替代品。

## 真实普通覆盖与尚欠矩阵

| 模块/回合 | 本阶段实际执行 | 明确未执行/仍欠项 |
|---|---|---|
| F1 规则与技能 | 在同一临时总库写全局/分 scope 普通规则、procedure/capability 技能及一份 Markdown reference；通过 CanonicalGuidance 和实际 OpenGuidance 规范布局逐项读取当前规则/目录/正文/资源；未知模型身份下生成普通路径/空 exclude 配置计划（不写宿主） | 实际零拷贝目录联接、软链/硬链/reparse、路径替换、unlink、安全物理专项，受信模型身份排除与宿主配置真实落地 |
| F4 + P5-3 + P5-6 | 真实普通层 1 动态切片、精确 UTF-8 行/字节边界、普通 Pinned 导航项→显式活跃父事务→普通确认状态、完整行保留/普通裁减、当前 materialize/read 的相同渲染结果；AGY camelCase、Codex/Claude Code SessionStart Hook 输出、dsh/Pi **内部桥接模板** startup/compact 纯格式化（不证明原生 ABI）；普通有界字节读 | 完整争议/线索排序与警示断路器、快照失效；实际受信接收器、原生事件来源、真实输入采集、AGY 首轮去抖及真实宿主压缩/重连；不以格式匹配宣称授权或注入成功 |
| P5-4 + #301/#291 | 不执行其联合回合 | 双 Worktree 绑定、旧代次迟到/guarded_handoff、跨密级/个体舱物理隔离、设备/看板真实联合回合仍待合法完整方案 |
| P5-5 | 三个普通确认状态数据；词法搜索、普通无词法匹配结果；实际 SQLite 索引三行、纯确定性两维本地编码、同义向量查询和混合召回 | 身份头失配等授权负向、真实 Embedding/LLM 请求 |
| P5-2 与安全门禁 | 无 | 真正命名管道、Unix 套接字、并发短/长连、权限/凭据/伪造来源/跨域、旧 pin/审批/保护挂载，四种停状态（capture_muted、workspace_paused、revoked、work_paused）、真实业务安全/负向矩阵；均不封装或变相转交 CI |
| Wave 2 动态探测 | 报告 `anchor_extract` / `local_engine` / `engine_cli` 中实际可找到的模块 | 只发现，不调用不明安全或真实宿主路径；`wave2_components_tested=[]` 不代表已进行轻量接线或完整联合验收 |

## 计时口径

报告为一条 JSON；普通功能硬检查失败返回非零，不使用会被 `python -O` 禁用的断言。
`status=ordinary_stage_passed` 仅指全部列明的普通检查通过；恒有
`synthetic=true`、`complete_matrix=false`、`real_external_harnesses=[]`、`model_network_calls=0`。
显式列 `not_run` 与原因；并未尝试的 IPC 延迟/归档免验快路径为 `null`（不是零）。

三个计时场景使用同一临时总库、日期、数据、预算和父事务，逐次核验完整返回对象
与基准相等；不以不同语义的操作耗时推断加速比。

- `fresh_interpreter_render`：每次启动隔离 Python 解释器，导入指定产品、打开同一普通总库、
  渲染、关闭该普通会话并完成进程返回。含解释器启动、产品载入和总库打开成本；
  OS 文件页缓存未清理，不是硬盘冷启动，也不是本机 IPC 往返。
- `existing_client_render`：已打开的普通 Client 动态渲染。
- `existing_client_cache_revalidation`：同一 Client 调用已物化普通快照的当前校验与读取；
  当前实现仍重验权威归档/完整投影，不是 OID-only 免验热路径，不能推出
  O(1)、O(Δ) 或真实宿主注入延迟。

默认每类 3 次，允许 1–20 次。使用 `perf_counter_ns`、nearest-rank P50/P95
（向上取整的序位统计量）及最大值、样本数、Python / OS 平台与计时范围。新解释器
单次超时 60 秒用于阻止生效范围内的普通程序长期卡住；不设置共享 CI 上的
毫秒性能通过阈值。不输出实际本机路径、总库内容、个人资料、凭据或模型日志。
源码与便携执行观测独立；实际三平台结论须有各自真实 Runner 的运行证据，
未经实测的架构复杂度、真实宿主与完整负向矩阵不得由本子集推导或关闭。
