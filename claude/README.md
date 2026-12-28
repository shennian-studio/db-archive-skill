# Claude Code 聊天记录导出

> 从本地 `~/.claude/` 提取 **Claude Code** 会话，导出为统一 `{role, content}` JSONL。只读，不碰 live 数据。

## 数据位置

| 数据 | 路径 | 说明 |
|------|------|------|
| 会话事件流 | `~/.claude/projects/{workspace-slug}/{session-uuid}.jsonl` | 每个会话一个 JSONL |
| 命令历史 | `~/.claude/history.jsonl` | **不是对话**，跳过 |
| 子代理 memory | `~/.claude/projects/*/memory/` | 跳过 |

`CLAUDE_CONFIG_DIR` 可覆盖默认 `~/.claude`。

## 关键结构

1. 每行一个事件，`type` 为 `user` / `assistant` / `attachment` /
   `queue-operation` / `last-prompt` / `summary`。
2. 对话在 `user` / `assistant` 事件的 `message.content` 里；
   content 是**字符串或块数组**（`text` / `tool_use` / `tool_result` /
   `thinking`），只取 `text` 块。
3. 事件用 `uuid` → `parentUuid` 串成链。
   **编辑旧消息并重发会分叉**：同一 `parentUuid` 挂两条子链。
4. `isSidechain: true` = 子代理（Task 工具）会话。
5. `summary` = 压缩检查点（无正文）。

## 分支策略（与 pi 导出器一致）

- **默认只提炼主分支**：取时间最晚的非 sidechain 事件为 live 尖端，
  沿 `parentUuid` 回溯到根。分叉出的旁支**不提炼**。
- `--all-branches`：全量导出（含旁支）。
- `--include-sidechains`：连子代理对话一起导出（默认跳过）。

## 快速开始

```bash
cd claude && python3 export_claude.py
python3 export_claude.py --all-branches
python3 export_claude.py --include-sidechains
```

## 输出格式

```
claude_chat_jsonl/
└── {workspace-slug}/
    └── {title}_{YYYYmmdd_HHMMSS}.jsonl
```

每行：`{"role": "user"|"assistant", "content": "..."}`

## 已知限制 / 未验证

- ⚠️ **本机只有 2 个测试会话（各 1 条 user 消息），没有真实对话样本**
  ——分叉、sidechain、summary、tool_use/tool_result 块都是按 schema
  推断 + 合成数据验证的，**未在真实 Claude Code 数据上端到端验证**
- 标题来源：Claude Code 会话文件**没有标题事件**，回退用第一条 user 文本
- `summary`/压缩事件按无正文跳过；若 Claude Code 某些版本把摘要写在
  `summary` 字段而非 `message`，需要补探针
- 同一线程分叉后标题+时间戳可能相同 → 文件名自动加 sessionId 前 8 位

## License

[MIT](../LICENSE) © 2026 chentianxiong123
