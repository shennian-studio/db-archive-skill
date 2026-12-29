# DSH (DeepSeek Harness) 聊天记录导出

> 从本地 `~/.dsh/` 提取 DSH 会话，解压 zstd JSONL，过滤噪声，统一导出为 `{role, content}` 格式。

## 数据位置

| 数据 | 路径 | 说明 |
|------|------|------|
| 会话事件流 | `~/.dsh/sessions/{workspace-slug}/{session-id}/session.v4.jsonl.zstd` | 每个会话一个 zstd 压缩 JSONL |
| token 统计 | `~/.dsh/storages/session_projcache/sessions/{session_id}.json` | `rows.tokenUsage` 含 input/output/cache tokens |
| 会话标题 | 事件流 `session/title` + projcache `rows.title` | 优先 provider 生成的标题 |
| workspace 注册 | `~/.dsh/storages/workspace.json` | workspace ID + 关联 session ID |

`DSH_HOME` 可通过环境变量 `DSH_HOME` 覆盖（默认 `~/.dsh`）。

## 分叉处理

dsh 会把同一个子代理任务**重复 spawn**，留下标题相同、
父会话相同、创建时间相同的多个近重复会话（本机 Windows 盘上
9 组 / 22 个旁支）。两种模式：

```bash
python3 export_dsh.py --forks all      # 默认：全量导出，监测并报告分叉
python3 export_dsh.py --forks longest  # 只留最长的分支，旁支去掉
```

分叉组 = `parentSession` 相同 **且** 标题相同。`longest` 保留组内
对话行数最多者（并列取最早创建）。主会话（无 parent）不参与分组。

## 快速开始

```bash
cd dsh && python3 export_dsh.py                   # 默认只导主会话（不含子 agent）
cd dsh && python3 export_dsh.py --subagents include  # 连子 agent 一起导出
cd dsh && python3 export_dsh.py --subagents only     # 只要子 agent
cd dsh && python3 export_dsh.py --out-dir /tmp/out    # 指定输出目录
cd dsh && python3 export_dsh.py --include-agent-messages  # 连 agent->agent 中继消息也导出
```

无需第三方依赖。需要 zstd 解压能力：优先 `zstd` CLI，其次 `zstdcat` / `unzstd` / `zcat`（WSL/MSYS2/w64devkit 自带）。

## 输出格式

```
dsh_chat_jsonl/
├── _manifest.json                 # 每个会话的元数据（origin/父会话/子 agent 标签/token）
└── {workspace-slug}/
    └── {title}_{YYYYmmdd_HHMMSS}.jsonl
```

每行：`{"role": "user"|"assistant", "content": "..."}`

- 文件名冲突（子 agent 批量生成时标题和创建秒数相同）会自动追加 `_{session_id 前12位}` 避免覆盖
- 输出目录在每次运行前整体清空（`shutil.rmtree`），是全新导出而非增量

## 主会话 vs 子 agent

DSH 会把任务委派给子 agent 执行，每个子 agent 是 `sessions/` 下的独立会话流。导出器通过 `session` 事件识别：

| 字段 | 主会话 | 子 agent |
|------|--------|----------|
| `origin` | 无 | `"subagent"` |
| `delegationDepth` | `0` | `>= 1` |
| `parentSession` | 无 | 父会话 id（如 `session-47d50a44-…`） |

辅助信号（`subagent/descriptor` 事件）：`provider`（`spawn`/`fork`）、`label`（任务标签）、`agentProvider`、`agentModel`、`mode`（`continuable`/`one-shot`）。

- `--subagents exclude`（默认）：只导出主会话，跳过子 agent
- `--subagents include`：主会话和子 agent 都导出
- `--subagents only`：只导出子 agent

`_manifest.json` 的 `sessions[]` 里每条记录带 `is_subagent` / `origin` / `delegation_depth` / `parent_session` / `parent_resolved` / `parent_title` / `subagent{label,mode,provider,agent_provider,agent_model}`。

> 注意：子 agent 会话里的 `user/message`（`source.kind == "user"`）通常是父 agent 下发的任务提示（seq 9 注入），不是真人输入；主会话里的 `user/message`（`source.kind == "agent-message"`，`form: relay`）是 agent 之间的中继消息，默认跳过，`--include-agent-messages` 可保留。

## 过滤规则

| 事件 | 处理 |
|------|------|
| `user/message` + `source.kind == "user"` | ✅ 导出 |
| `user/message` + `source.kind != "user"`（runtime-context / skill-catalog / time-context / compact-checkpoint / tool-jobs / model-selection / user-approval / agent-message 等） | ❌ 跳过 |
| `assistant/message` | ✅ 导出 |
| `system/message` / `developer/message` / `compaction/summary` / `tool/call` / `tool/result` / `step/*` / `turn/*` / `agent/inbox/spliced` 等 | ❌ 跳过 |

## 已知限制

- 无数据库，纯文件系统（zstd JSONL 事件流 + projcache JSON）
- token 统计从 projcache 读取，非会话内嵌（导出时会打印 `[tokens: in=X out=Y]`）
- 若 zstd 解压命令都不在 PATH，脚本会报 WARN 并跳过该文件
- 父会话 id 形如 `automation-…` 的子 agent 无法解析到本地父会话（`parent_resolved: false`，属正常）

## License

[MIT](../LICENSE) © 2026 chentianxiong123
