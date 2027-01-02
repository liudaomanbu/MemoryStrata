# 历史宿主会话离线提纯（Q-G4）

本模块兑现 [历史宿主会话 JSONL 根规范 §3](vault-native-and-history-intake.md#3-历史宿主会话-jsonl-离线确定性提纯与收件契约q-g4) 的独立提纯、预览和精确重验部分。**它不是已获准的 Book / Journal 收件入口，不会向层 2、层 3 或个体舱写入，也不启动 Worker、网络、宿主或 LLM**。仅由可信本机使用者/后续受控控制面明确选择已经核准的历史原件。不得把传入的路径、来源声明、空墓碑表或通过重验的 SHA 当成授权。

## 使用

选择清单是 UTF-8 JSON，以下所有值均为虚构示例。源码入口：

~~~
python -m memorystrata.history_intake preview --selection /fiction/selection.json
python -m memorystrata.history_intake validate --selection /fiction/selection.json --expect <预览的sha256>
~~~

~~~
{
  "sources": [{
    "root": "/fiction/approved-archive",
    "path": "example.jsonl",
    "source_ns": "synthetic-archive",
    "dialect": "codex-rollout-legacy-v1",
    "session_stream_id": "synthetic-session",
    "source_kind": "history_archive"
  }],
  "excluded_roots": [],
  "known_occurrences": {},
  "known_snapshots": {},
  "tombstones": []
}
~~~

- root 须为明确绝对非根目录，path 只允许该目录内显式列出的 JSONL 相对文件名（不扫描目录）；source_kind 也可为 human_original_directory。固定拒绝受管前缀、个体舱、Git、派生缓存、高敏/侧链等目录名称、链接及重解析点；额外密级、受管区、派生缓存的实际绝对根必须由调用者完整列入 excluded_roots，本模块不探测真实总库或配置。读取前后核普通文件与身份、大小及时间，无主目录自动发现、无跟随外部对象。物理路径护栏不是新 OS 沙箱或本机用户的权限认证。
- 不允许以任意 ID 另起来源命名空间来规避清除与幂等。source_ns 和 session_stream_id 由获得真实源授权的控制面固定，后者与受支持日志信封中的会话 ID 核对。tombstones 为最新确切发生 ID 集合；known_occurrences 将既有发生 ID 映射到经核 original_content_sha256（实时 Hook 重叠接线后需提供同源同发生对应关系）。候选 identity_aliases 明示已由同一结构合法事件共同观察到的原生 ID / client ID 各自独立标识与对应摘要；任一已证别名墓碑先于任何 known 查询，任一 known 异文阻断候选。相同候选不会重复吐出正文；同发生异原文待核，已清除优先只返回 cleared，不返回原文字节。空表仅适用于无已知接纳或清除的合成例，不能证明真实账本不存在墓碑。
- known_snapshots 将此前精确复核的 source.selection_id 对应到其 {bytes, sha256}，再次读取同一源时必须完整保留旧 LF 封口前缀；新尾可重新预览，前缀变更隔离待核。旧预览本身对任何追加、改写、选择、已知身份映射或墓碑变化均失效。validate 独立连续读取两次并重算清单；不匹配只返 changed，不吐出旧或新正文。这是离线快照复验，不保证多个持续改写源的原子事务；最终接纳必须由下一阶段受控单写入口重核当下授权和墓碑。
- 输出 JSON 为**至少私域的本机预览**，可见文本和原始帧摘要不应发送给任何未获准端点或公开渠道。源始终留在原位置，模块不持久化输出或临时原件，不主动复制源文件；隔离清单只给选源序号、原始字节位置和固定原因。单文件最大 16 MiB，单次总量 64 MiB / 10 万帧，超界明确待核，不静默截断或全目录导入。受管接纳并不使用这里的命名预设替代当前 tier_id 和实际保护能力。

## 方言、发生标识与诚实证据

- codex-rollout-legacy-v1：已知 rollout 的 session_meta、event_msg/user_message 与 agent_message 完整事件、response_item 结构化消息、推理和工具调用/结果；仅已见证日志的可见事件候选，原始模型上下文 message 不能单凭 role=user 冒充真人原话。codex-rollout-items-v1 另识别明确的 item_completed/ UserMessage、AgentMessage 与若干结构化工具项；同一 ID/明确共享 client_id 的同原文镜像才归并。没有 ID 的上下文镜像、无法证实共享身份的结果、未识别附带媒体和渲染形式进入待核，不靠正文相同硬配对。已知的 system/developer、HookPrompt、reasoning、侧链、未展示草稿等结构化帧剥离；真人引用相同标题或标记不触发剥离。
- claude-code-jsonl-v1：已知结构化 type / message.role / uuid / sessionId 的用户文本与工具块，以及能够确定完整的单条 assistant 终态文本记录；isMeta、isSidechain、thinking、redacted_thinking 等依结构化字段处理。相同 API message.id 的多行部分、无完成标记、未知版本语法和未证附件等一律待核。当前为明确支持的窄形状，不把所有 Claude 版本或 AGY 私有日志格式猜作兼容；新的、不可证的 fork 来源或已复制的旧历史亦待核。
- 参考原理来源：OpenAI Codex 公开 [rollout policy](https://github.com/openai/codex/blob/main/codex-rs/rollout/src/policy.rs)、[protocol items](https://github.com/openai/codex/blob/main/codex-rs/protocol/src/items.rs) 与 [rollout tests](https://github.com/openai/codex/blob/main/codex-rs/rollout/src/tests.rs)，Claude Code 官方 [会话与转录说明](https://code.claude.com/docs/en/how-claude-code-works)、[Hooks 字段说明](https://code.claude.com/docs/en/hooks)。均仅用于结构契约理解，不抓取或搬运真实个人日志；方言标识表示本适配器实现的已知形状版本，非对商业宿主的全部发行版本/实际安装的验收承诺。
- 分类走现存 security.screen 与显式高敏路径/类别、完整组合文本与工具参数结果、元数据检查，先于脱敏与分片。只在已识别的工具结构及其参数/结果成员中解析完整 JSON 对象、数组与结构化文本组合，解码后递归重跑同一分类；不把一般真人/模型文字强猜 JSON。已核同一会话头部的高保护条件须传播到其确切发生镜像，尚不能区分的关联发生挂起待核；其受损/未封口帧或已知消息的无可辨 ID 结构错误也保留同声明流歧义，不从损坏正文猜 ID，不冻结已结构证明不同原生发生或别源。未发现正则命中不等于公开或 DLP 全覆盖，最低私域；高敏和不明分类挂起、凭据形状硬拦，私有思考及原始工具大回显不进入正文，受控净化/工具足迹只标为 purified。未知/重复 JSON 键（任意层）、损坏 UTF-8 和未 LF 封口帧只待核，无 last-wins。单条工具记录从不证明成功。自报主体、模型、时刻标未核实，实际授权人、代签人、执行者、实交受众和发生时间证明独立保留 unknown；明确委托/自动化标为 unverified_owner_relay；同一精确共享 ID 的原始响应镜像内明示的委托元字段也参与合流，不因仅选择另一份可见表示而丢失。没有任何当前权限票据。
- identity 绑定受控源命名空间、宿主方言族、原生会话流、分域原生消息/动作 ID 或 client ID；两者字符串即使相同也不天然相等。仅同一合法结构事件显式携带两域 ID 才作双向别名，存在多对一或一对多歧义只挂起不合流；合法组优先展示 client 标识以便衔接既有早期提交观察，保留所有已证别名并对任一别名执行墓碑/known 校验。无 ID 时采用固定 LF 字节起点及其之前的完整源流前缀 SHA，实际帧的起止字节和 SHA 另记。跨目录同流的完整已知事件严格前缀才标 verified_prefix，完全相同则 duplicate；分叉的不同原生 ID 保留，重复共同前缀归并，不能结构区分的同位异文报冲突。不会因为正文相同而吞掉确实不同的原生轮次，也不把多个日志观察计作相互独立的事实证据。原生 ID 与选择、适配器版本、存储分片分离。
- parts 的 raw_byte_span 为原始 JSONL 帧半开字节区间，raw_sha256 为该完整帧的哈希；representation_byte_span / part_sha256 为提纯表示的字节分片及摘要，二者严禁混称。每片最多 8192 字符 / 16384 UTF-8 字节，完整按索引、总数、同帧摘要、表示字节区间逐一核对并重组，再核整份表示摘要。不会把提纯文本哈希当成整个原始日志证据。追加不重编既有封口候选的分片；已知发生不重投。不同源版本含歧义时需后续真实收件器复核。
- preview 提供候选、去重、墓碑、隔离与剥离清单及其确定性 SHA-256；validate 仅证明这次明确的快照和选择表据实重验。verified_with_pending 表示快照未变化但存在待核项，不是完整验收；worker_eligible 恒为 false，因为本单未接真实 Journal / Book 窄提交门禁。固定 action_scope=none、公共客观底座第 3 层候选、新生舱 0 字节。

## 便携包与验收边界

本单仅在构建器 MODULES 增加 history_intake；不改变顶层命令注册和包指南清单。在隔离目录中通过解释器明确选择封装模块，走同一 preview/validate 实现，例如：

~~~
python -I tools/build_zipapp.py dist/memorystrata.pyz
python -I dist/memorystrata.pyz doctor
python -I -c 'import sys, runpy; sys.path.insert(0, sys.argv.pop(1)); runpy.run_module("memorystrata.history_intake", run_name="__main__")' dist/memorystrata.pyz preview --selection /fiction/selection.json
~~~

不使用私有日志、真实宿主文件、真实密级分区或权限、真实物理链接/重解析点/IPC 与业务数据验收。模块本地普通合成、正式 CI、实际宿主、真实 GUI 与真实总库证据分别记录。Book / Journal、Worker、最新墓碑权威链接、真实授权与小批真实归档验收留待后续 #426 / #88 明确接线和核验。
