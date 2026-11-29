# pi-coding-agent 聊天记录导出

> 从本地 `~/.pi/agent/` 提取 **pi-coding-agent（`@earendil-works/pi-coding-agent`）** 会话，读取 JSONL 事件流，过滤噪声，统一导出为 `{role, content}` 格式。只读，不碰 live 数据。

> ⚠️ **pi 与 omp 是两个不同工具**：pi-coding-agent 数据在 `~/.pi/`、包是 `@earendil-works/pi-coding-agent`，message 事件**没有 `attribution` 字段**（omp 有）。导出 omp（`@oh-my-pi`）请用 `../omp/`，不要混用。

## 数据位置

| 数据 | 路径 | 说明 |
|------|------|------|
| 会话事件流 | `~/.pi/agent/sessions/{workspace}/**/{ts}_{session-id}.jsonl` | 每个顶层会话一个 JSONL 事件流 |
| 子代理会话 | `~/.pi/agent/sessions/{workspace}/{parent-session-id}/{task}.jsonl` | 嵌套在父会话目录，**自动跳过** |
| 会话标题 | `~/.pi/agent/pi-web-session-index.json` → `entries[].info.firstMessage` | 事件流里**无 title 事件**，用 firstMessage 兜底 |

`PI_HOME` 可通过环境变量 `PI_HOME` 覆盖（默认 `~/.pi`）。本机 `~/.pi/agent` 是指向 `/mnt/shared/.pi/agent` 的软链，真实数据在共享盘。

## 快速开始

```bash
cd pi && python3 export_pi.py
```

无需第三方依赖（只用标准库）。**只读**：会话 JSONL 直接读，绝不写 `~/.pi/`。

## 输出格式

```
pi_chat_jsonl/
└── {workspace-slug}/
    └── {title}_{YYYYmmdd_HHMMSS}.jsonl
```

每行：`{"role": "user"|"assistant", "content": "..."}`

## 过滤规则（pi schema：无 attribution）

| message role | content part | 处理 |
|------|------|------|
| `user` | `text` | ✅ 导出（pi 无 attribution 字段，全当真实用户输入） |
| `assistant` | `text` | ✅ 导出 |
| `assistant` | `thinking` | ❌ 跳过（思考过程） |
| `assistant` | `toolCall` | ❌ 跳过（工具调用） |
| `assistant` | `image` | ❌ 跳过 |
| `toolResult` | — | ❌ 跳过 |
| `system` | — | ❌ 跳过（系统 reminder） |
| `custom` / `model_change` / `thinking_level_change` / `session` | — | ❌ 跳过 |

## 标题说明

pi 会话 JSONL **没有 `title` / `title_change` 事件**，`session.title` 也是 None。标题来源：`pi-web-session-index.json` 的 `firstMessage`（按 session id 匹配）→ 否则回退 session id。若 `firstMessage` 是多行，`safe()` 会把换行折叠成空格。

## 已知限制

- 本机 `/mnt/shared/.pi/agent/` 下**没有 `history.db` / `agent.db`**，因此标题无法从数据库读取，只能靠 `pi-web-session-index.json` 的 firstMessage 兜底
- 会话 JSONL 可能含非 UTF-8 字节（如从 Windows 拷贝来的会话被注入 GBK 碎片），导出用 `errors="replace"` 容错，坏字节替换为 `�`
- token 用量本导出未统计（pi 的会话事件流无 token 汇总字段）

## License

[MIT](../LICENSE) © 2026 chentianxiong123
