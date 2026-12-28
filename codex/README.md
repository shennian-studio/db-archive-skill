# OpenAI Codex CLI 聊天记录导出

> 从本地 `~/.codex/` 提取 **Codex CLI（`codex` / `codex-tui`）** 会话，导出为统一 `{role, content}` JSONL。只读，不碰 live 数据。

## 数据位置

| 数据 | 路径 | 说明 |
|------|------|------|
| 会话事件流 | `~/.codex/sessions/YYYY/MM/DD/rollout-{ts}-{thread}[_{page}].jsonl` | 一个逻辑线程可分成多个**页面文件** |
| 会话标题 | `~/.codex/session_index.jsonl` → `thread_name` | 稀疏（只有部分线程有） |

`CODEX_HOME` 可通过环境变量覆盖（默认 `~/.codex`）。

## 关键结构（与 pi/omp 不同）

1. **分页（paginated history）**：每个文件的 `session_meta.history_base.thread_id`
   指向前一页文件名里的 `_page` 后缀。还原完整对话要沿这条链回溯到根页，再按
   根→尖顺序拼接。
2. **分支是文件级的**：分支页的 `history_base` 指向它分叉的那一页；
   不同页面的 message id **零重叠**（实测 0 overlap），所以拼接时不会重复。
3. 事件是 `{timestamp, ordinal, type, payload}`，对话在 `response_item` 事件里
   `payload.type == "message"`，正文 part 是 `input_text`（用户）/ `output_text`（助手）。
4. **harness 注入的用户轮**（`<environment_context>` 等）通过
   `internal_chat_message_metadata_passthrough.content_item_kinds != ["user.text"]`
   或 `provenance.type == "harness"` 识别并跳过。
5. `compacted` 事件 = 上下文压缩标记，无正文，跳过。
6. `developer` 角色的消息跳过（不是人机对话）。

## 快速开始

```bash
cd codex && python3 export_codex.py
```

默认按**线程尖端**导出（每个尖端一份完整对话，含其全部祖先页）。
`--standalone` 改为每个 rollout 文件单独导出（不拼接，通常会丢上下文）。

## 输出格式

```
codex_chat_jsonl/
└── {workspace-slug}/
    └── {title}_{YYYYmmdd_HHMMSS}.jsonl
```

每行：`{"role": "user"|"assistant", "content": "..."}`

同一线程的多个分支会共享祖先页内容，因此**同一段对话可能出现在多个导出文件里**
（这是分支结构的固有特性，不是 bug）。若两个分支尖端标题和时间戳相同，文件名
自动加尖端 id 前 8 位避免覆盖。

## 已知限制

- 标题来源稀疏：`session_index.jsonl` 只有少量条目，缺失时回退 `cwd`，再回退线程 id
- `history_base` 链是 Codex 0.17x 的布局；更老/更新版本若改字段名需要重新探针
- token 用量未统计（rollout 里有 `token_usage_record` 事件，但非会话级汇总）

## License

[MIT](../LICENSE) © 2026 chentianxiong123
