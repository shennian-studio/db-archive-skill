# Claude Code 会话导出 — AI 操作手册（SKILLS）

> 给 AI 编程助手读的操作手册。把本目录丢给任意 AI 编程助手，它能自己判断前置条件、跑命令、校验结果。

## 能力
- 从本地 `~/.claude/projects/` 提取 Claude Code 会话 JSONL，清洗成统一 `{role, content}`
- **只提炼主分支**：取时间最晚的非 sidechain 事件为 live 尖端，沿 `parentUuid` 回溯
- 可选：`--all-branches`（含旁支）、`--include-sidechains`（含子代理对话）
- 过滤 harness 事件（attachment / queue-operation / last-prompt）、`summary` 压缩点、工具块

## 前置条件（按顺序自检）
| # | 检查 | 命令 | 不满足时 |
|---|------|------|----------|
| 1 | `~/.claude/projects/` 存在 | `ls ~/.claude/projects/` | 没装 Claude Code 或目录被改 → 问用户，可设 `CLAUDE_CONFIG_DIR` |
| 2 | 有会话文件 | `find ~/.claude/projects -name '*.jsonl' \| grep -v memory \| wc -l` | 0 → 没有会话可导 |
| 3 | `python3` 可用 | `python3 -V` | 装 Python 3.8+ |

## 输出契约
```
claude_chat_jsonl/
└── {workspace-slug}/
    └── {title}_{YYYYmmdd_HHMMSS}.jsonl
```
- 每行 `{"role": "user"|"assistant", "content": "..."}`
- `role` 只允许 `user` / `assistant`

## 命令
```bash
cd claude && python3 export_claude.py                    # 默认：只主分支
python3 export_claude.py --all-branches                  # 全量（含旁支）
python3 export_claude.py --include-sidechains            # 含子代理
CLAUDE_CONFIG_DIR=/path python3 export_claude.py         # 换目录
```
只读运行，不改 `~/.claude/` 下任何文件。

## 数据模型（必须理解再动手）

### 事件类型
| type | 说明 | 导出？ |
|------|------|--------|
| `user` / `assistant` | 对话（`message.role` + `message.content`） | ✅ 只取 text 块 |
| `ai-title` | 标题（`aiTitle` 字段） | 提取标题 |
| `attachment` | harness 附件（agent_listing 等） | ❌ |
| `mode` / `permission-mode` | 模式切换 | ❌ |
| `system` | 流程标记（turn_duration 等） | ❌ |
| `file-history-snapshot` / `file-history-delta` | 文件历史 | ❌ |
| `queue-operation` / `last-prompt` | 内部队列/标记 | ❌ |

### message.content
- 字符串，或块数组
- 块类型：`text`（✅ 导出）/ `tool_use` / `tool_result` / `thinking`（❌ 跳过）

### 链与分支
- `uuid` → `parentUuid` 串链，**父节点可以是非对话事件**（图必须建在全部事件上）
- **分叉**：同一 `parentUuid` 挂多条子链（编辑旧消息重发产生）
- **主分支判定**：时间最晚的非 sidechain 事件为尖端，回溯到根
- `isSidechain: true` = 子代理（Task 工具）对话，默认跳过
- 标题：最后一条 `ai-title` 的 `aiTitle` > 第一条 user 文本
- 压缩：回溯遇到 `compact_boundary`（parentUuid 为 null）时改走
  `logicalParentUuid`，把压缩前历史接回主链

## 校验（导出后必跑）
```bash
# 1. JSON 合法 + role 唯一
python3 -c "import json,glob,collections
roles=collections.Counter();bad=0
for f in glob.glob('claude_chat_jsonl/**/*.jsonl',recursive=True):
  for l in open(f,encoding='utf-8'):
    if not l.strip():continue
    o=json.loads(l);roles[o['role']]+=1
print(roles)"
# 只允许 user / assistant

# 2. 会话数对账
python3 export_claude.py | grep "Found"

# 3. 确认分叉被剔除：同一 parentUuid 不应在输出里出现两次
```

## 失败模式对照表
| 现象 | 原因 | 处理 |
|------|------|------|
| `Found 0 session files` | CLAUDE_CONFIG_DIR 错 / 无会话 | 设 `CLAUDE_CONFIG_DIR` |
| 输出只有 1 行 | 样本本身只有 1 条对话 | 正常；用真实多轮会话验证 |
| 主分支看起来像旁支 | 时间戳不规范/缺失 | 检查 `timestamp` 字段格式；必要时改用文件序 |
| 用户消息里出现工具结果 | content 块类型判断漏了 | 检查 `tool_result` 块是否被正确跳过 |
| 分叉后两个输出同名 | 标题+时间戳相同 | 已自动加 sessionId 前 8 位 |

## 硬约束（给 AI 跑时遵守）
1. **只读**：不写 `~/.claude/` 下任何文件。
2. **不删不改**会话 JSONL。
3. 导出目录 `claude_chat_jsonl/` 不入库（含隐私）。
4. 真实样本中 `isSidechain` 全为 false；子代理行为基于合成数据验证。
   若遇到 sidechain 样本，先跑校验节确认再信结果。
