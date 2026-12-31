# 开放规则与技能：受控的本机只读桥接

规则与技能是跨 LLM／Harness 的行为规范和方法，不是记忆事实、原件或人工确权结果。来源是可信所有者选定真实根下的 `AGENTS.md` 与受控技能目录（旧布局 `.agents/skills/<名称>/SKILL.md` 或总库规范布局 `skills/<名称>/SKILL.md`）。桥接不把文件内容写入记忆层 2／层 3，不执行文件里提出的动作。

## 启用方式

通过可信本机所有者的完整工作区配置，为要挂载的作用域加一个可选映射。不配置就不会扫描工作目录或父项目，也不会自动挂载个人目录。客户端或模型不能给自己加映射。以下是配置片段，不能单独使用：

```json
{
  "open_guidance": {
    "sample": {
      "root": "/local/synthetic/example",
      "skills": {
        "sample-review": {
          "kind": "capability",
          "satisfied_by": ["verified-example-model"]
        }
      }
    }
  }
}
```

- `root` 是所有者明确审核的本机绝对项目根，不接受相对路径、网络地址或带上跳的路径。需要在多个作用域共享时，给每个获准作用域分别声明根。
- `layout` 可选，只接受固定且大小写精确的两个枚举值：缺省或 `"dot_agents"` 继续读取 `<root>/.agents/skills/<名称>/SKILL.md`；`"canonical"` 显式读取 `<root>/skills/<名称>/SKILL.md`。两种都从根读取 `AGENTS.md`，资源从所选技能目录的 `references/` 或 `assets/` 读取；不接受自定义目录、路径字符串或其他枚举，不自动探测、回退或合并两个布局。旧配置无需迁移，任何未知值在配置校验时拒绝。
- Phase 5 总库权威源可由可信所有者按既有批准作用域将 `root` 明确指向 `guidance/global/` 或 `guidance/scopes/<scope>/` 的真实绝对目录并填写 `"layout": "canonical"`。例如将上方映射的 `root` 改为合成路径 `/local/synthetic/guidance/scopes/sample` 并增加该字段。源端无需、也禁止为兼容旧布局创建 `.agents/skills` 的链接、联接或第二份副本。只读取显式选定的真实目录，规则和技能与保密等级仍彻底解耦；不从布局推导作用域或授予新权限。
- 映射内的 `skills` 是可选的适配元数据，只列需要特别标记的技能。未列出的开放技能为 `procedure`。已有内联 `rules`、`skills` 仍受支持。新增内联技能可省略 `level`；旧配置若已带 `level`，仍保留原有授权及污点，不能靠新桥接降级读取。不要为解除密级而把旧受限技能移到开放目录。
- 工作区和作用域的原访问授权不变。配置和实际读取内容仍经既有 `screen(...)` 检查疑似凭据和部分高敏标识。它不是通用隐私分类器；只应配置所有者维护、已审核为非敏感的目录，不挂载含凭据、真实业务数据或可被不可信进程改写的目录。
- `AGENTS.md` 作为规则项出现在 `guidance.rules`。同一作用域下，已配置的同名规则和技能优先。未获准内联技能也不会回退到同名开放文件。

## 三级渐进披露

1. **启动摘要**：现有 `memory_start` 仍只在 `guidance.skills` 返回 `name` + `trigger`。文件的 `description` 转为 `trigger`；不注入技能正文、路径、分类、模型标识、`metadata` 或 `allowed-tools`。为完整拒绝带凭据的技能，读取器会在上限内在本机扫描原文；不会投递或缓存正文。
2. **按需读正文**：现有 `memory_skill` 按明确名称返回 Markdown 正文，不返管理头、不跟随链接、不授予新权限。`procedure` 不因模型能力被拦；`capability` 只在独立验证的模型唯一标识命中 `satisfied_by` 时过滤。可信本机适配器可向 `Workspace.guidance` 传入 `verified_model`；映射未知时不屏蔽。配置的模型名不是证据，MCP／JSONL 客户端不能自己提供可信标识，点名也不授予跨域权限。
3. **按需点读资源**：可信本机适配器对同一已授权技能显式传入 `resource="references/name.md"` 或 `assets/name.txt`。资源须以 Markdown 链接或行内代码在该技能正文里标明，只读单层目录的 UTF‑8 `.md`／`.txt` 普通文件，仍重验技能和作用域并扫描实际资源。不会自动跟链接、读脚本目录、执行脚本、改文件、联网或外发。不新增 MCP 工具或入参。

### 可信适配器调用示例

下面的 `ws` 是已打开的工作区，`session` 是已签发且作用域仍生效的会话。三个调用互相独立，每次重验作用域与当前模型适配，不用上次显示过某条目作为授权。

```python
catalog = ws.guidance(session, "sample", verified_model=verified_id)
body = ws.guidance(session, "sample", skill="sample-review", verified_model=verified_id)
note = ws.guidance(session, "sample", skill="sample-review",
                   resource="references/tool.txt", verified_model=verified_id)
```

- **Level 1**：只生成目录项；不会拆分或拼接正文，也不打开附属文件。`SKILL.md` 的本机整文件安全扫描仍然必要：含不安全正文的技能连目录项也不出现。这里的“懒加载”指不把正文或资源预装入会话，并非完全不读取文件字节。
- **Level 2**：只读该技能此刻的正文，保留换行，不展开链接。将 `verified_id=None` 表示“可信映射未知”，不把配置中的模型显示名当作已核身份。例：一个能力补足型技能仅标定为在 A 版本已满足，A 版精确匹配则不列、不读；换成尚未标定的 B 版或未知映射则保留。私有规程在三种情况下都保留，但始终受作用域授权约束。
- **Level 3**：只点读正文当前明确引用的一份允许的文本。可以把脚本适用条件、合成工具名等写在 `references/tool.txt`；返回的是这份**引用说明**，不会跟进其中的路径或读、运行脚本。原有调用只支持本机受信适配器取资源；未扩充 MCP 参数。无权、引用已移除、选择器或文件不合法时统一返回 `{"status":"denied"}`，不附原文、目标或错误路径。

技能头遵循 [Agent Skills 开放格式](https://agentskills.io/specification) 的 `name` 和 `description`，名称必须与目录一致。便携包不引入 YAML 依赖：支持普通／单引号／双引号字符串和基本多行标记，不解释 YAML 别名、构造器或任意复杂对象。其他元数据可留在本机文件，不产生授权。示例：

```markdown
---
name: sample-review
description: 核对虚构样例是否列齐预设项目；缺项就停。
---
确认每个示例内容均来自合成输入。
必要时可读[空白模板](references/template.md)。
```

## 运行边界

- 双布局共享同一逐级无跟随／Windows 重解析点拒绝与文件句柄检查、有限解析、公开级 `screen` 和三级披露逻辑。仅读明确根下的 UTF‑8 常规单链接文件，拒绝符号链接、目录重解析点、硬链接、异常路径。单文件最多 64 KiB，启动枚举最多 128 项；无效文件不参与目录，点读返回普通 `denied`，不返回绝对路径或原始错误。本桥接不是 OS 沙箱。
- `start` 的行数和字节预算仍有效；过大的 `AGENTS.md` 可能触发 `budget_exceeded`。启动规则宜短，其余内容按需查。
- 外部规则或技能修改后重新启动加载。既有 `memory_refresh` 仍只核查原记忆／工作记忆快照，不承诺感知开放文件修改。需要撤销已签发会话时，仍使用既有受信工作区配置发布／暂停流程。
- 合成入口验证使用便携包的现有 stdio MCP 链路；双布局只扩展受信所有者的配置枚举，不新增模型工具或入参、不安装宿主、不接通自动同步或真实开场注入，不代表真实宿主自动加载、实际模型身份校验或真实跨宿主联调已完成。

## 目标演进契约：多档位模型日常混用动态适配与案例隔离（`#308 P-8 / Q-S1~Q-S4`，待落码）

截至 `main` 现行 `v1` 代码，`context.startup` 与 `Client` 按名加载均未传入模型标识（恒按 `None` 保守可见），且按名读取仍复用同一 `visible(...)` 判断。经 [#308 v18](https://github.com/liudaomanbu/MemoryStrata/issues/308) 与 [#390 安全根模型规范](https://github.com/liudaomanbu/MemoryStrata/blob/90df305973a26d3ad89504fb812a538f240bc1ef/docs/security-model.md) 会审拍板，后续统一端到端升级按以下目标契约实施（不把目标规范冒充现行已交付行为）：

1. **「用途 × 生效方式」双轴正交**：单一权威制品库拆开用途（`procedure | capability`）与生效方式（`候选参考 | q3_level2_only | owner_approved_level1`）。已按 `Sink-4` 确认完整闭包的 Level 1 `procedure` 维持静态映射；已按 `Sink-4` 钉选完整生效闭包的 Level 1 `capability` 移出宿主静态全扫与 `kind="rules"` 父映射祖先目录，改由本机中心引擎按会话实时动态投影触发摘要（不按窗口改写共享 `skills.json` 或软链）；`q3_level2_only` 严守启动与每轮动态注入**零名称、零描述暴露**。
2. **非安全级 `surface_model` 与三态按名读语义（`#245` 保持冻结）**：`surface_model` 仅用于已批准 Level 1 `capability` 的可选提示显隐，按「受信适配器当轮实际选定（带会话/回合/绑定代次栅栏，丢弃迟到旧回调）→ 可证实不可热切的固定连接默认 → `unknown` 保守可见」经可配置精确别名归一取值（禁前缀模糊猜家族、禁读可被他窗覆盖的全局默认或模型自报），**绝不填充 `verified_model`、绝不介入 [#381 密级根模型](https://github.com/liudaomanbu/MemoryStrata/blob/90df305973a26d3ad89504fb812a538f240bc1ef/docs/confidentiality-model.md) A 类保密准入或 `persona.carrier_model`**。读取拆清三层语义：① 默认自动推荐（受 `visible` 控制）；② 同作用域现获准公开技能的低摩擦普通参考点读（不恢复常驻、不冒称主人新指令）；③ 本轮真实用户显式点名覆盖（绑定主体、会话、原生回合、唯一技能及版本，禁 `force=true` 或 MCP 模型猜名伪装，仍核作用域成员权、撤权、资源与脚本执行门）。
3. **回归案例隔离与偏好/实测分栏可逆退役**：`origin_model` 仅记录当时所选档位与环境下观察到失败；回归夹具（允许为空）独立存放于一切映射祖先与清单目录之外，夹具正文、文件名、判据与日志须通过完整 `(C, K_c)` 路线核验（不把 `screen()` 当降密许可），外部 `K_i` 样本仅占不可信数据槽、判分器与答案独立冻结零写权。同一技能版本分栏记录**可撤回手工/梯队显示偏好**与**干净无技能基线实测证据**（独立小额预算原子预占、跨窗去重）；唯显式非空 `active_models[]`（含轻量主力档）逐格覆盖才建议可逆适配休眠 `retired`（分列标明配置隐藏 vs 实测通过；新档加入、版本/宿主工具条件变化或实测复现反例仅使受影响的实测证据格及由其派生的自动抑制失效重算，保留仍适用的显式所有者手工/梯队显示偏好且不将偏好覆盖报作实测能力通过，始终不复活未批准或已撤权版本）。
