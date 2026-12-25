# 本机 IPC 安全传输底座（Phase 5）

本模块只负责本机内核字节通道，不打开总库，不发行 `Client` / `Session`，不收集原件、不操作账本、不授予任何宿主/模型/任务/角色权限。它不监听 TCP/IP、不会访问公网。SID/UID 与本机握手只证明传输对端的有限身份，绝不替代 `Broker`、会话污点、任务代次、分区授权、撤权和采信前重验。现有 stdio / JSONL 业务入口与安全边界不变；真实中心引擎、单写队列及原生宿主集成另属 Wave 2，当前只允许隔离合成回调。

## 端点及内核边界

- Linux / macOS：受信调用方预先选择绝对运行目录（当前 UID 拥有，权限恰为 0700，叶目录不能是链接）。工作区短标识散列为路径型 AF_UNIX socket 名，0755、符号链接等拒绝；创建后核 0600、当前 UID、socket 类型、目录/节点 inode。Linux 用 SO_PEERCRED；macOS/BSD 用 getpeereid；双向核对 UID，不能回退到无 peer credential 模式。只在持有独立排他 flock、验证旧节点、连接明确被拒绝且节点仍同 inode 时清理陈旧 socket。活动或不明对象不删，锁文件按设计留在私有目录，禁止在其他进程工作时删除锁文件。
- Windows：固定机器本地 `\\.\pipe\memorystrata-*`，从真实进程 Token 取 User SID；每一实例显式保护 DACL `D:P(A;;GA;;;<CurrentUserSID>)`，非继承 handle。实际安全描述符要求受保护非空 DACL、仅当前 SID 的单个 ALLOW ACE（无额外宽授权）；客户端、服务端分别核对内核报告的对端进程 User SID，并核实际 DACL。首实例带 FILE_FLAG_FIRST_PIPE_INSTANCE；每实例带 PIPE_REJECT_REMOTE_CLIENTS。客户端按固定名连接，不用通配远端路径、不申请 generic write 可能附带的 CREATE_PIPE_INSTANCE 权，连接忙或未出现仅在截止前有限微退避。
- Windows 预建固定实例池，字节流使用重叠 I/O 的独立事件、绝对期限及取消；CancelIoEx 请求返回不代表已完成；独立事件信号后仍核查 GetOverlappedResult 的实际结果（成功或明确的已结束取消/管道关闭/EOF 状态）才释放相关缓冲。普通等待也使用此终态判定。ERROR_IO_INCOMPLETE / IO_PENDING、未在有界等待内确认或不明确的 API 错误，一律保留该操作的 native 缓冲与记录，并在当前进程拒绝继续使用 IPC、不回收该实例供新连接、不声称已验证停机。正常反复请求由客户端关闭或明确终止握手后回收，不能响应未读就断开；不以无界 FlushFileBuffers 冒充有界关闭。回收服务实例时核查 DisconnectNamedPipe 的返回，只接受成功或明确无对端的 ERROR_PIPE_NOT_CONNECTED；ERROR_NO_DATA 可能只是客户端已关、服务端仍需断开，不作为断开成功。CloseHandle（成功为非零）与本模块拥有的描述符 LocalFree（成功为 NULL）结果也检查；未知失败拒绝复用、每个自有句柄只尝试关闭一次，池内其他句柄仍各自尽力清理，不凭线程退出声称停机。

参考 Win32 官方 [CreateNamedPipeW](https://learn.microsoft.com/windows/win32/api/namedpipeapi/nf-namedpipeapi-createnamedpipew)、[Named Pipe Security](https://learn.microsoft.com/windows/win32/ipc/named-pipe-security-and-access-rights)、[GetSecurityInfo](https://learn.microsoft.com/windows/win32/api/aclapi/nf-aclapi-getsecurityinfo)（官方明确支持 named pipe，按 SE_FILE_OBJECT 从已打开 handle 获取，不用仅按名称检查；[低级描述符 API 对象表](https://learn.microsoft.com/windows/win32/secauthz/low-level-security-descriptor-functions)）、[CancelIoEx](https://learn.microsoft.com/windows/win32/api/ioapiset/nf-ioapiset-cancelioex)、[GetOverlappedResult](https://learn.microsoft.com/windows/win32/api/ioapiset/nf-ioapiset-getoverlappedresult)、[DisconnectNamedPipe](https://learn.microsoft.com/windows/win32/api/namedpipeapi/nf-namedpipeapi-disconnectnamedpipe)、[ConnectNamedPipe](https://learn.microsoft.com/windows/win32/api/namedpipeapi/nf-namedpipeapi-connectnamedpipe)、[CloseHandle](https://learn.microsoft.com/windows/win32/api/handleapi/nf-handleapi-closehandle)、[LocalFree](https://learn.microsoft.com/windows/win32/api/winbase/nf-winbase-localfree)。

## 验收证据的边界

真实内核管道测试按当前系统执行，不将纯内存字节通道或模拟接口称为三平台真机。默认真实端点失败即失败；仅经本执行云环境实测无法创建 AF_UNIX（EPERM）后，显式 `MEMORYSTRATA_IPC_LOCAL_ENV_SKIP=1` 且再次观察到同一实际 EPERM，才单列本地未覆盖。该本地证据标记在 CI / GitHub Actions 环境下无效，不改变默认工作流。真实宿主、模型、生产数据和高密分区不属于本模块验收。

## 协议 v1 与跨语言对接格式

所有帧为严格 UTF-8 JSON 对象、LF 分隔（无消息压缩、无 TCP）。每帧 LF 前最大 1 MiB；读取过程中缓冲不超过 1 MiB + 1 字节，超过直接停止；非法编码、重复 JSON 键（不区分大小写）、非有限数、非法顺序均拒绝。响应同限。不发送原始密钥、错误仅含固定短码、不回显原文。密钥由受信端 `new_key()` 用 CSPRNG 生成 32 字节，通过受信配置交给两端；本底座不生成磁盘凭据、不在协议中传 key、不管理用户授权。

1. **服务端第一帧**：`{"type":"challenge","server_challenge":"<64 lowercase hex>"}`，CSPRNG 单次随机数，每个连接单独生成。
2. **客户端第一帧**：`{"type":"hello","protocol_version":1,"workspace_id":"sandbox","program_digest":"<64 lowercase hex>","client_nonce":"<64 lowercase hex>","proof":"<64 lowercase hex>"}`。其中 workspace 是受信配置中长度 1–64 的小写 ASCII 标识（首字符字母或数字，其余可含 `_.-`），程序摘要是受信构造确定的包版本摘要（不由模型决定），客户端 nonce 每次独立生成。服务端只允许这些字段；先校验 HMAC 与工作区，再校验版本和包摘要，错误工作区/密钥/乱序一律拒绝业务回调。
3. **服务端确认**：`{"type":"authenticated","proof":"<64 lowercase hex>"}`。双方对证明使用恒定时间比较；客户端验证之后才发业务帧。
4. **业务帧**：`{"type":"request","body":{...}}` → `{"type":"response","body":{...}}`。每连接串行；没有混合密级、广播或授权字段。外层错误为 `{"type":"error","code":"denied"}`（例如 `protocol_mismatch`、`program_mismatch`、`bad_frame`、`frame_too_large`、`response_too_large`、`timeout`），断开即终止。不得自动重发已可能到达服务端的任何业务帧。

双向 HMAC-SHA256 的**精确输入字节**（Node.js 可用内置 crypto，不依赖 JSON 对象序列化顺序）：

```python
message = b"MemoryStrata-local-ipc-v1\0" + b"\0".join(
    s.encode("ascii") for s in (
        role, str(protocol_version), workspace_id, program_digest,
        server_challenge, client_nonce
    )
)
proof = hmac.new(key, message, hashlib.sha256).hexdigest()
```

`role` 为字面 `client` 或 `server`；key 是真实 32 字节而非 hex 文本；其余按上述严格 ASCII 文本格式拼接，零字节分隔。该协议只作同机传输配对，不是加密消息或签发业务凭证。

## Python 受信宿主使用方式（仅合成示例）

```python
from memorystrata.local_ipc import Endpoint, LocalServer, new_key, connect, request_once

# fixture_dir 为已创建且通过上文权限检查的合成目录。
endpoint = Endpoint("sandbox", fixture_dir)
key = new_key()
program_digest = synthetic_program_sha256  # 受信计算的真实包摘要

def echo_only(body, context):
    context.check()                     # 检查取消与 monotonic 截止
    return {"echo": body}

with LocalServer(endpoint, key, program_digest, echo_only) as server:
    with connect(endpoint, key, program_digest) as client:
        client.request({"synthetic": "first"})
        client.request({"synthetic": "second"})
    request_once(endpoint, key, program_digest, {"synthetic": "short"})
```

- 默认 8 个固定 worker/预建实例，最大实例参数上限 64；Unix 依赖有限内核 backlog，Windows 客户端仅在连接尚未成功前针对 busy/未出现有限退避。没有无界应用队列，也不声称无限并发零失败。每个 connect+握手、每个独立业务帧都是 monotonic 绝对期限，读/写小块轮询可取消；回调不拼接未知异常文本。
- `RequestContext.connection_id` 每连接由服务端产生，只给可信本地回调用于传输追踪；`deadline` 与 `cancelled` 是协作式取消契约。传输撤权 `server.revoke(connection_id)` 只停止该通道后续工作；关闭后不重发、不换会话绕过。业务是否已开始或提交必须由独立 Broker/提交契约判定，不能把 timeout 当作未执行。
- `server.close(timeout)` 有界返回实际关闭状态；不再接新业务回调，设置取消事件、取消未决 I/O；若不合作的回调、清理失败或内核状态未核实，返回 False，不谎称已停。只读 `server.wait(timeout)`（不发起取消）与 `server.stopped` 使用同一已验证关闭条件：worker 和空闲监控均已收尾、没有已知错误且没有未核实 native I/O；单纯退出线程或结束等待不等于关闭已验证。客户端 `close(timeout)` 同样在自身通道已确认清理且无未核实 native 状态时才返回 True；普通关闭错误或未知句柄清理失败持续返回 False，不重复关闭或重新建连以掩盖失败。不会强杀回调或回滚既有业务。正常 Windows 响应后维持帧循环直到 EOF；致命错误仅有界等待 peer drain，超时可断但不执行新业务。无界 FlushFileBuffers 禁用。可信回调必须是短时有界，不能把本协议当成任意任务执行器。
- 可选 `idle_timeout` 在无活动连接且时间到达时自动请求停机；`idle_ready` 是受信、短时只读的额外空闲判定，由未来引擎确认其队列/消化状态。当前未建立真实 Dreamer 队列或自动拉起进程，不把本机传输空闲等同于全引擎无未提交业务。
