# 开放规则与技能：受控的本机只读桥接

规则与技能是跨 LLM／Harness 的行为规范和方法，不是记忆事实、原件或人工确权结果。来源是项目根的 `AGENTS.md` 和 `.agents/skills/<名称>/SKILL.md`。桥接不把文件内容写入记忆层 2／层 3，不执行文件里提出的动作。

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

- 仅读明确根下的 UTF‑8 常规单链接文件，拒绝符号链接、目录重解析点、硬链接、异常路径。单文件最多 64 KiB，启动枚举最多 128 项；无效文件不参与目录，点读返回普通 `denied`，不返回绝对路径或原始错误。本桥接不是 OS 沙箱。
- `start` 的行数和字节预算仍有效；过大的 `AGENTS.md` 可能触发 `budget_exceeded`。启动规则宜短，其余内容按需查。
- 外部规则或技能修改后重新启动加载。既有 `memory_refresh` 仍只核查原记忆／工作记忆快照，不承诺感知开放文件修改。需要撤销已签发会话时，仍使用既有受信工作区配置发布／暂停流程。
- 合成入口验证使用便携包的 stdio MCP 链路，不代表真实宿主自动加载、实际模型身份校验或真实跨宿主联调已完成。
