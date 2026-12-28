# Codex CLI 会话导出 — AI 操作手册（SKILLS）

> 给 AI 编程助手读的操作手册。把本目录丢给任意 AI 助手，它能自己判断前置条件、跑命令、校验结果。

## 能力
- 从本地 `~/.codex/` 提取 Codex CLI 全部会话 rollout 文件，清洗成统一 `{role, content}` JSONL
- **自动拼接分页历史**：沿 `session_meta.history_base.thread_id` 链回溯到根页，按根→尖导出完整对话
- **自动处理分支**：每个分支尖端导出一份（含共享的祖先页）
- 过滤 harness 注入轮（`<environment_context>`）、`developer` 角色、`compacted` 标记、工具调用

## 前置条件（按顺序自检）
| # | 检查 | 命令 | 不满足时 |
|---|------|------|----------|
| 1 | `~/.codex/sessions/` 存在 | `ls ~/.codex/sessions/` | 没装 Codex CLI 或 CODEX_HOME 被改 → 问用户，可设 `CODEX_HOME` |
| 2 | `python3` 可用 | `python3 -V` | 装 Python 3.8+ |
| 3 | rollout 文件存在 | `find ~/.codex/sessions -name 'rollout-*.jsonl' | wc -l` | 为 0 → 没有会话可导 |

## 输出契约
```
codex_chat_jsonl/
└── {workspace-slug}/
    └── {title}_{YYYYmmdd_HHMMSS}.jsonl
```
- 每行 `{"role": "user"|"assistant", "content": "..."}`
- `role` 只允许 `user` / `assistant`
- `content` 是清洗后的人机对话文本

## 命令
```bash
cd codex && python3 export_codex.py            # 默认：按线程尖端拼接导出
python3 export_codex.py --standalone           # 每页单独导出（不拼接）
```
只读运行，不改 `~/.codex/` 下任何文件。可设 `CODEX_HOME` 指向别处。

## 数据模型（必须理解再动手）

### rollout 文件（JSONL 事件流）
| 事件 type | 说明 | 导出？ |
|-----------|------|--------|
| `session_meta` | session_id / history_base.thread_id / cwd / timestamp | 提取（用于拼接） |
| `response_item` + payload.type=`message` | 对话（role=user/assistant/developer） | user/assistant 的文本 ✅；developer ❌ |
| `response_item` + payload.type=`function_call` / `function_call_output` / `reasoning` / `custom_tool_call*` | 工具调用/思考 | ❌ |
| `event_msg` / `token_usage_record` / `turn_context` / `world_state` / `compacted` | 流程/统计/压缩标记 | ❌ |

### message 结构
```json
{"type":"message","id":"msg_…","role":"user",
 "content":[{"type":"input_text","text":"…"}],
 "internal_chat_message_metadata_passthrough":{
   "content_item_kinds":["user.text"],
   "content_item_metadata":[{"provenance":{"type":"user"}}]}}
```
- 正文 part：`input_text`（用户）/ `output_text`（助手）；也兼容 `text`
- **harness 轮**：`content_item_kinds` 全不是 `user.text`，或 `provenance.type == "harness"` → 跳过

### 分页与分支
- 文件名 `rollout-{ts}-{thread}[_{page}].jsonl`：`_page` 后缀是**本页 id**
- `session_meta.history_base.thread_id` = 前一页 id；链到 `None` 为根页
- 分支 = 多个页面的 `history_base` 指向同一父页
- 不同页面 message id **不重叠**，拼接按 id 去重即可

### 标题
`session_index.jsonl` 的 `thread_name`（按线程 id 匹配）→ 回退 `cwd` → 回退线程 id。

## 校验（导出后必跑）
```bash
# 1. JSON 合法性 + role 唯一性
python3 -c "import json,glob,collections
bad=0;roles=collections.Counter()
for f in glob.glob('codex_chat_jsonl/**/*.jsonl',recursive=True):
  for l in open(f,encoding='utf-8'):
    if not l.strip(): continue
    o=json.loads(l); roles[o['role']]+=1
print(roles)"
# 只允许 user / assistant

# 2. 会话数对账（尖端数 = 输出文件数）
python3 export_codex.py | grep "thread tip"

# 3. 同一线程多分支 → 祖先内容会重复出现（设计行为，不是 bug）
```

## 失败模式对照表
| 现象 | 原因 | 处理 |
|------|------|------|
| `Found 0 rollout files` | CODEX_HOME 错了 / Codex 版本把会话放别处 | 设 `CODEX_HOME`；确认 `~/.codex/sessions` |
| 输出行数远少于预期 | 用了 `--standalone`，没拼接祖先页 | 去掉该参数（默认拼接） |
| 两个分支导出互相覆盖 | 标题+首条时间戳相同 | 已自动加尖端 id 前 8 位；若仍覆盖，手动区分 |
| 用户消息里出现 `<environment_context>` | harness 注入轮未被识别 | 检查 `content_item_kinds` / `provenance` 字段名是否变化 |
| 链断裂（某页的 base 指向不存在的文件） | 旧版本或文件被删 | 该页当独立会话导出，不报错 |

## 硬约束（给 AI 跑时遵守）
1. **只读**：不写 `~/.codex/` 下任何文件。
2. **不删不改** rollout 文件、`session_index.jsonl`。
3. 导出目录 `codex_chat_jsonl/` 不入库（含隐私）。
4. 同一线程的多分支共享祖先内容，重复出现是**预期行为**。
