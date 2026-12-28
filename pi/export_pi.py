#!/usr/bin/env python3
"""pi-coding-agent (@earendil-works/pi-coding-agent) chat export — sessions JSONL -> unified JSONL.

NOTE: pi-coding-agent is a SEPARATE tool from omp (@oh-my-pi). It has its own data home
(~/.pi), its own package (@earendil-works/pi-coding-agent), and a different message schema.
Do NOT conflate with omp/export_omp.py (which reads ~/.omp and filters on message.attribution).

Data sources (all read-only, never mutates the live data):
  Sessions:  {PI_HOME}/agent/sessions/**/*.jsonl   (one event-stream file per session)
  Titles:    {PI_HOME}/agent/pi-web-session-index.json -> info.firstMessage (best effort)

pi 的会话事件流不是线性对话，而是带 parentId 的有向图：
  - 同一 parent 可挂多条子链（分叉 / fork），文件里两条分支都会留下事件
  - context_edit 事件标记“删除/替换”某条消息（replacement=null 即删除），
    但日志是追加写的，被删消息仍留在文件里
  - context_edit 本身也是链上的节点：它后面那条消息的 parentId 指向
    context_edit 事件自己的 id，而不是被删的消息
  - 分支可以跨文件：一个会话文件里最新的消息，其 parentId 可能指向
    另一个会话文件里的节点（从别处 branch 出来的新会话）

因此导出必须：
  1. 先扫全部会话文件，建全局 id -> parentId 图（message + context_edit 都算节点）
  2. 对每个会话，从它最新的消息沿 parentId 回溯，得到“当前活跃链”
  3. 只导出这条链里属于本文件的节点（默认）；--all-branches 时导出
     本文件全部文本消息，但仍然剔除被 context_edit 删除的节点

Schema notes (verified against real pi-coding-agent data):
  - message events have NO `attribution` field at all -> every role=user message is real input
  - message roles present: user / assistant / toolResult / system
  - content parts: {type: text|thinking|toolCall|image}; text carries the dialogue
  - session event carries id/timestamp/cwd; NO title/title_change events exist
    -> title falls back to pi-web index firstMessage, then session id

Filter rules (noise out, dialogue in):
  message role=user          -> export   (no attribution concept; all real user input)
  message role=assistant     -> export text parts only (skip thinking / toolCall / image)
  message role=toolResult    -> skip
  message role=system        -> skip     (system reminder)
  custom / model_change / thinking_level_change / session -> skip

Output:  {cwd}/pi_chat_jsonl/{workspace_slug}/{title}_{YYYYmmdd_HHMMSS}.jsonl
         Each line: {"role": "user"|"assistant", "content": "..."}
"""
import argparse
import json
import os
import re
import shutil
import sys
from datetime import datetime

PI_HOME = os.environ.get("PI_HOME", os.path.expanduser("~/.pi"))
SESSIONS_DIR = os.path.join(PI_HOME, "agent", "sessions")
TITLE_INDEX = os.path.join(PI_HOME, "agent", "pi-web-session-index.json")
OUT_DIR = os.path.join(os.getcwd(), "pi_chat_jsonl")


def safe(s, maxlen=80):
    # Strip control chars / newlines first (multi-line firstMessage would otherwise
    # embed a literal newline in the output filename), then collapse whitespace.
    s = re.sub(r'[\x00-\x1f\x7f]', " ", s)
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r'[\\/:*?"<>|]', "_", s)
    s = s.strip().rstrip(".")
    return s[:maxlen] or "untitled"


def fmt_iso(iso_str):
    """ISO 8601 (UTC) -> local YYYYmmdd_HHMMSS."""
    if not iso_str:
        return "unknown"
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        return dt.astimezone().strftime("%Y%m%d_%H%M%S")
    except Exception:
        return "unknown"


def extract_text(content):
    """Extract dialogue text from a message content array.
    pi content parts are dicts {type: text|thinking|toolCall|image}; only `text` is dialogue.
    Bare-string parts are kept as a fallback (rare in pi data)."""
    if not content:
        return ""
    if isinstance(content, str):
        return content.strip()
    parts = []
    for p in content:
        if isinstance(p, dict) and p.get("type") == "text":
            t = p.get("text", "")
            if t:
                parts.append(t)
        elif isinstance(p, str) and p.strip():
            parts.append(p.strip())
    return "\n".join(parts).strip()


def find_session_files():
    """Return TOP-LEVEL session files only.
    Nested files (workspace/parent-session/task.jsonl) are subagent sessions — skip per METHODOLOGY."""
    found = []
    if not os.path.isdir(SESSIONS_DIR):
        return found
    base_depth = SESSIONS_DIR.count(os.sep) + 1   # the workspace level
    for root, _, files in os.walk(SESSIONS_DIR):
        if root.count(os.sep) != base_depth:
            continue
        for fn in files:
            if fn.endswith(".jsonl"):
                found.append(os.path.join(root, fn))
    return found


def load_titles():
    """Read pi-web-session-index.json -> {session_id: firstMessage}.
    pi has NO history.db / session_titles and NO title events; the web index's
    firstMessage is the best available title. Best-effort: missing/corrupt -> {}."""
    titles = {}
    if not os.path.isfile(TITLE_INDEX):
        return titles
    try:
        idx = json.load(open(TITLE_INDEX, encoding="utf-8"))
        for _path, entry in (idx.get("entries") or {}).items():
            info = entry.get("info") or {}
            sid = info.get("id")
            fm = info.get("firstMessage")
            if sid and fm:
                titles[sid] = fm
    except (json.JSONDecodeError, OSError):
        pass
    return titles


def parse_session(path):
    """Read one session event stream (read-only).

    Returns dict with:
      session_id, created_iso, ws_slug
      msgs    : {id: {"role","text","parent","ts"}} for EVERY message role
                (parentId chains run through toolResult/toolUse/system too)
      order   : [message ids in file order]
      parent  : {id: parentId} for messages AND context_edit events
      deleted : set of ids removed/replaced by context_edit
      n_context_edit
    """
    session_id = None
    created_iso = None
    ws_slug = None
    msgs = {}
    order = []
    events = []        # ordered ('msg', id, None) / ('edit', editId, targetId)
    parent = {}
    deleted = set()
    n_ce = 0

    # errors="replace": tolerate corrupt/injected bytes in a single session file
    # (e.g. a Windows-copied session with a null-byte run + GBK fragment) instead
    # of crashing the whole archive run.
    with open(path, encoding="utf-8", errors="replace") as fh:
        for idx, line in enumerate(fh):
            line = line.strip()
            if not line:
                continue
            try:
                o = json.loads(line)
            except json.JSONDecodeError:
                continue
            t = o.get("type", "")
            if t == "session":
                session_id = o.get("id")
                created_iso = o.get("timestamp")
                ws_slug = safe(os.path.basename(os.path.dirname(path)))
            elif t == "context_edit":
                n_ce += 1
                tgt = o.get("targetId")
                eid = o.get("id")
                if eid:
                    parent[eid] = o.get("parentId")
                if tgt:
                    deleted.add(tgt)
                events.append(("edit", eid, tgt))
            elif t == "message":
                msg = o.get("message", {})
                mid = o.get("id")
                role = msg.get("role")
                text = extract_text(msg.get("content")) if role in ("user", "assistant") else ""
                msgs[mid] = {
                    "role": role,
                    "text": text,
                    "parent": o.get("parentId"),
                    "ts": o.get("timestamp"),
                    "order": idx,
                }
                order.append(mid)
                parent[mid] = o.get("parentId")
                events.append(("msg", mid, None))
    return {
        "session_id": session_id,
        "created_iso": created_iso,
        "ws_slug": ws_slug,
        "msgs": msgs,
        "order": order,
        "parent": parent,
        "events": events,
        "deleted": deleted,
        "n_context_edit": n_ce,
    }


def live_chain(data):
    """Reconstruct the CURRENT conversation by replaying the event stream
    in file order, the way pi itself maintains the active chain.

    pi's event log is append-only and branches:
      - message whose parentId is the current tail -> append (normal)
      - message whose parentId is an EARLIER chain node -> the user
        branched from there: the old continuation is dropped and the
        new branch becomes live (this is the fork case)
      - message whose parentId is missing/dangling (ancestor compacted
        away, or in another file) -> treat as continuation, keep it
      - context_edit(targetId) -> the edit event SPLICES INTO the chain
        in place of the target (the message after it parents to the
        edit's own id), so the chain stays connected

    Returns message ids on the live chain, oldest first (edit nodes
    and messages deleted by context_edit are excluded).
    """
    msgs = data["msgs"]
    chain = []
    pos = {}          # id -> index in chain

    def truncate_after(idx):
        for m in chain[idx + 1:]:
            pos.pop(m, None)
        del chain[idx + 1:]

    for kind, a, b in data["events"]:
        if kind == "edit":
            # a = edit event id, b = targetId (message being replaced)
            if b in pos:
                i = pos.pop(b)
                chain[i] = a
                pos[a] = i
            elif a not in pos:
                chain.append(a)
                pos[a] = len(chain) - 1
            continue
        mid = a
        if mid not in msgs:
            continue
        parent = msgs[mid]["parent"]
        if parent is None:
            chain[:] = [mid]
            pos = {mid: 0}
        elif parent in pos:
            truncate_after(pos[parent])
            chain.append(mid)
            pos[mid] = len(chain) - 1
        else:
            # dangling parent (compacted away / in another file):
            # pi treats the newest activity as a continuation
            chain.append(mid)
            pos[mid] = len(chain) - 1

    # drop nodes that a later context_edit removed
    return [m for m in chain if m in msgs and m not in data["deleted"]]


def export_session(path, out_dir, titles_db, all_branches=False):
    data = parse_session(path)
    session_id = data["session_id"]
    created_iso = data["created_iso"]
    ws_slug = data["ws_slug"]
    msgs, order = data["msgs"], data["order"]
    deleted = data["deleted"]

    if all_branches:
        # legacy behaviour, minus messages pi has deleted:
        # every text message in file order (both sides of a fork included)
        chain = [m for m in order if m in msgs and m not in deleted and msgs[m]["text"]]
        note = "all-branches"
    else:
        chain = [m for m in live_chain(data)
                 if m in msgs and msgs[m]["text"]]
        note = "live-chain"

    lines_out = []
    for mid in chain:
        m = msgs[mid]
        lines_out.append(json.dumps({"role": m["role"], "content": m["text"]},
                                    ensure_ascii=False))

    if not lines_out:
        return session_id, None, 0, note, 0, 0

    # title precedence: pi-web firstMessage > session id
    title = titles_db.get(session_id) or session_id or "untitled"
    title = (title or "untitled")

    ts_str = fmt_iso(created_iso)
    ws_slug = ws_slug or "unknown"
    out_sub = os.path.join(out_dir, "pi_chat_jsonl", ws_slug)
    os.makedirs(out_sub, exist_ok=True)
    out_file = os.path.join(out_sub, f"{safe(title)}_{ts_str}.jsonl")
    with open(out_file, "w", encoding="utf-8") as f:
        f.write("\n".join(lines_out) + "\n")

    text_total = sum(1 for m in order if msgs[m]["text"])
    return session_id, title, len(lines_out), note, len(chain), text_total


def build_global_graph(files):
    """First pass over every session file: global id -> parentId map."""
    gparent = {}
    for path in files:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    o = json.loads(line)
                except json.JSONDecodeError:
                    continue
                t = o.get("type", "")
                if t in ("message", "context_edit"):
                    i = o.get("id")
                    if i:
                        gparent[i] = o.get("parentId")
    return gparent


def main():
    ap = argparse.ArgumentParser(description="Export pi-coding-agent sessions to unified JSONL.")
    ap.add_argument("--all-branches", action="store_true",
                    help="export every text message in file order (legacy behaviour: "
                         "includes side branches; still drops messages deleted by "
                         "context_edit). Default exports only the current live chain.")
    args = ap.parse_args()

    shutil.rmtree(OUT_DIR, ignore_errors=True)
    print(f"PI_HOME = {PI_HOME}")
    print(f"Output  = {OUT_DIR}")
    print(f"Mode    = {'all-branches (legacy)' if args.all_branches else 'live chain (default)'}")
    print()
    files = find_session_files()
    print(f"Found {len(files)} session files under {SESSIONS_DIR}")
    if not files:
        print("No sessions found. Is PI_HOME correct?")
        sys.exit(1)

    titles_db = load_titles()
    print(f"Loaded {len(titles_db)} titles from pi-web-session-index.json")
    print()

    total = 0
    ok = 0
    empty = 0
    forked = 0
    dropped = 0
    text_total = 0
    for i, path in enumerate(sorted(files), 1):
        sid, title, n, note, chain_len, order_len = export_session(
            path, os.getcwd(), titles_db, all_branches=args.all_branches)
        label = safe(title or sid or "unknown", 40)
        if n > 0:
            ok += 1
            total += n
            if order_len > chain_len:
                forked += 1
                dropped += order_len - chain_len
            extra = f"  [skip {order_len - chain_len} off-chain]" if order_len > chain_len else ""
            text_total += order_len
            print(f"  {i:3d}/{len(files)}  {label:42s}  {n:5d} lines{extra}")
        else:
            empty += 1
            print(f"  {i:3d}/{len(files)}  {label:42s}  (no user/assistant text)")

    print()
    print(f"Done: {ok} sessions exported, {empty} empty, {total} total dialogue lines")
    print(f"Text messages seen: {text_total}")
    if not args.all_branches:
        print(f"Sessions with off-chain (branch/deleted) messages: {forked}")
        print(f"Off-chain messages NOT exported: {dropped}")
    print(f"Output: {OUT_DIR}")


if __name__ == "__main__":
    main()
