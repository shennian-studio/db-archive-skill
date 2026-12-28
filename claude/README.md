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
   `mode` / `permission-mode` / `system` / `ai-title` /
   `file-history-snapshot` / `file-history-delta` / `last-prompt` /
   `queue-operation`。
2. 对话在 `user` / `assistant` 事件的 `message.content` 里；
   content 是**字符串或块数组**（`text` / `tool_use` / `tool_result` /
   `thinking`），只取 `text` 块。
3. 事件用 `uuid` → `parentUuid` 串成链。**父节点常常不是对话事件**
   （attachment / system / mode 等），所以图必须建在全部事件上。
4. **编辑旧消息并重发会分叉**：同一 `parentUuid` 挂两条子链
   （真实样本里 48 个分叉点）。
5. `ai-title` 事件携带标题（`aiTitle`），取最后一条。
6. `isSidechain: true` = 子代理（Task 工具）会话。
7. `system` 事件是流程标记（如 `turn_duration`），无正文。

## 压缩（compaction）处理

真实样本里的压缩长这样：

```
system / compact_boundary   parentUuid=null  logicalParentUuid=<压缩前尾部>
user   / isCompactSummary=true               ← 8KB 的摘要，非人输入
user   / <local-command-caveat>…             ← 命令回显
user   / <command-name>/compact</command-name>
```

导出器对齐方式：
- 回溯到 `compact_boundary` 时，**沿 `logicalParentUuid` 继续进入压缩前历史**
  （文件是追加写的，压缩前消息仍在）→ 导出的是**完整原始转录**
- `isCompactSummary` 摘要消息**跳过**（harness 生成，非人输入）
- `<local-command-caveat>` / `<command-name>` 命令回显**跳过**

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

## 已验证（真实数据）

- 真实会话 530 行事件：166 user / 204 assistant / 48 个分叉点
- 主链 54 行（24 user + 30 assistant），时间单调递增
- `--all-branches` 55 行（多 1 条分叉旁支）
- `ai-title` 标题取到最后一条

## 已知限制

- 真实样本里 `isSidechain` 全为 false（子代理分叉行为只在合成数据上验证过）
- `summary` 压缩事件未见真实样本，按无正文跳过
- 同一线程分叉后标题+时间戳可能相同 → 文件名自动加 sessionId 前 8 位

## License

[MIT](../LICENSE) © 2026 chentianxiong123
