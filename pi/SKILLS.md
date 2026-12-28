# pi-coding-agent 聊天记录导出 — AI 操作手册（SKILLS）

> 给 AI 编程助手读的操作手册。把本目录丢给任意 AI 助手，它能自己判断前置条件、跑命令、校验结果。

## 能力
- 从本地 `~/.pi/agent/` 提取 **pi-coding-agent（`@earendil-works/pi-coding-agent`）** 全部**顶层**会话
- 读 JSONL 事件流，过滤噪声，统一导出 `{role, content}` JSONL
- 自动跳过嵌套子代理会话、toolResult / system / thinking / toolCall / image
- 标题来自 `pi-web-session-index.json` 的 `firstMessage`（pi 事件流里无 title 事件）
- 输出格式与 hermes/opencode/crush/dsh 一致，可跨工具对比

> ⚠️ 这是 **pi-coding-agent**，不是 omp（`@oh-my-pi`）。两者数据目录、包名、message schema 都不同——pi 的 message 事件**没有 `attribution` 字段**，omp 有。别用 omp 的导出器来跑 pi 数据。

## 前置条件（按顺序自检）
| # | 检查 | 命令 | 不满足时 |
|---|------|------|---------|
| 1 | `~/.pi/agent/sessions/` 存在 | `ls ~/.pi/agent/sessions/` | 没装 pi 或 PI_HOME 被改 → 问用户，可设 `PI_HOME` |
| 2 | `python3` 可用 | `python3 -c "import sqlite3"` | 装 Python 3.8+ |

## 输出契约
```
pi_chat_jsonl/
└── {workspace-slug}/
    └── {title}_{YYYYmmdd_HHMMSS}.jsonl
```
- 每行 `{"role": "user"|"assistant", "content": "..."}`
- `role` 只允许 `user` / `assistant`
- `content` 是清洗后的人机对话文本

## 命令
```bash
cd pi && python3 export_pi.py
```
只读运行，不改 `~/.pi/` 下任何文件。可设 `PI_HOME` 指向别处（如本机真实数据在 `/mnt/shared/.pi`）。

## 数据模型（必须理解再动手）

### 会话事件流（JSONL）
每个顶层 `~/.pi/agent/sessions/{workspace}/{ts}_{session-id}.jsonl`：

| 事件 type | 说明 | 导出？ |
|------|------|--------|
| `session` | 会话元数据（id, timestamp, cwd） | 提取 |
| `message` | 消息（role + content parts） | 按 role 过滤 |
| `custom` / `model_change` / `thinking_level_change` | 无（pi 数据里基本不出现） | ❌ |

### message 的 role + content part（pi 无 attribution）
| role | content part | 处理 |
|------|------|------|
| `user` | — | ✅ 全导出（无 attribution 概念，全为真实输入） |
| `assistant` | `text` | ✅ |
| `assistant` | `thinking` / `toolCall` / `image` | ❌ |
| `toolResult` / `system` | — | ❌ |

content 是 part 数组，part 为 dict `{type: text|thinking|toolCall|image}`；只有 `type=="text"` 的 `text` 字段进对话。

### 标题来源
`pi-web-session-index.json` → `entries[].info.firstMessage`（按 session id 匹配）> session id。
事件流里**没有** title / title_change 事件，`session.title` 为 None。

## 校验（导出后必跑）
```bash
# 1. JSON 合法性
python3 -c "import json,glob
bad=0
for f in glob.glob('pi_chat_jsonl/**/*.jsonl', recursive=True):
    for i,l in enumerate(open(f,encoding='utf-8'),1):
        if not l.strip(): continue
        try: json.loads(l)
        except: bad+=1; print('坏行',f,i)
print('坏行',bad)"

# 2. 会话数对账（顶层，排除嵌套子代理）——两者必须相等
find ~/.pi/agent/sessions -mindepth 2 -maxdepth 2 -name '*.jsonl' | wc -l   # 源端顶层数
find pi_chat_jsonl -name '*.jsonl' | wc -l                                  # 导出数

# 3. role 唯一性
python3 -c "import json,glob,collections;c=collections.Counter()
for f in glob.glob('pi_chat_jsonl/**/*.jsonl',recursive=True):
    for l in open(f,encoding='utf-8'):
        if l.strip(): c[json.loads(l)['role']]+=1
print(dict(c))"   # 只允许 user / assistant

# 4. 文件名无换行（标题含 \n 时 safe() 必须折叠）
find pi_chat_jsonl -name '*.jsonl' -print0 | tr '\0' '\n' | grep -c $'\n\n' || echo "0 个含换行文件名"
```

## 失败模式对照表
| 现象 | 原因 | 处理 |
|------|------|------|
| 导出数 != 源端顶层数 | 标题含换行导致文件名嵌入 `\n`，`find \| wc -l` 多算 | 用 `python3 -c "import glob;print(len(glob.glob('pi_chat_jsonl/*/*.jsonl')))"` 重新数；确认 `safe()` 折叠了控制字符 |
| 出现 `system` / `toolResult` 文本 | 过滤规则被改 | 恢复 SKILLS 里的 role 表 |
| 标题全 fallback 到 session id | `pi-web-session-index.json` 缺失 | 正常——回退 id，可考虑补索引 |
| 单个会话文件报 UnicodeDecodeError | 该会话被注入非 UTF-8 字节 | 已用 `errors="replace"` 容错，坏字节→`�`；若仍崩，检查文件是否被并发写入 |
| 导出了子代理会话 | 误把嵌套 JSONL 当顶层 | `find_session_files` 只取 workspace 层（`-mindepth 2 -maxdepth 2`） |

## 硬约束
1. **只读**——会话 JSONL 直接读；绝不写 `~/.pi/`
2. `role` 只有 `user` / `assistant`；toolResult / system / thinking / toolCall / image 全不进输出
3. **跳过嵌套子代理会话**（`workspace/parent-session/task.jsonl`）
4. **多分支**：先建全局 `id->parentId` 图，再按文件顺序前向 replay 出当前活跃链
   （分叉丢弃旧延续、`context_edit` 在链中替换目标、悬空 parentId 当延续保留），
   默认只导活跃链；`--all-branches` 导全部（仍剔除已删消息）
4. 输出目录 `pi_chat_jsonl/` 在 `.gitignore`（不提交隐私数据）
5. pi ≠ omp：不要用本导出器跑 `~/.omp/` 数据，也不要反过来
