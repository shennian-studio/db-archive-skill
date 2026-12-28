#!/usr/bin/env python3
"""Claude Code chat export — session JSONL -> unified JSONL.

Claude Code stores one JSONL event stream per session under

    {CLAUDE_CONFIG_DIR}/projects/{workspace-slug}/{session-uuid}.jsonl

Key structure facts:
  - Each line is an event with a `type`. Dialogue lives in `type`
    "user" / "assistant" events, whose `message` carries
    {role, content}; content is a string OR an array of blocks
    (text / tool_use / tool_result / thinking).
  - Events form a chain via `uuid` -> `parentUuid`. Editing and
    resubmitting a message FORKS the chain: two events share the
    same parentUuid (a branch point). Only one branch is live.
  - `isSidechain: true` marks subagent (Task tool) conversations —
    skipped by default, like every other exporter skips subagents.
  - `type: "summary"` is a compaction checkpoint (no dialogue).
  - `type: "attachment" / "queue-operation" / "last-prompt"` are
    harness bookkeeping — skipped.

Export strategy (branch-aware, same idea as the pi exporter):
  1. Build uuid -> parentUuid graph.
  2. Walk back from the newest event to the root -> the LIVE
     (main) branch. Side branches and sidechains are dropped.
  3. `--all-branches` exports every text message in file order
     (legacy superset, keeps side branches).
  4. `--include-sidechains` keeps subagent conversations too.

Read-only: session files are only read.
"""
import argparse
import glob
import json
import os
import re
import shutil
import sys
from datetime import datetime

CLAUDE_HOME = os.environ.get(
    "CLAUDE_CONFIG_DIR",
    os.environ.get("CLAUDE_HOME", os.path.expanduser("~/.claude")))
PROJECTS_DIR = os.path.join(CLAUDE_HOME, "projects")
OUT_DIR = os.path.join(os.getcwd(), "claude_chat_jsonl")


def safe(s, maxlen=80):
    s = re.sub(r'[\x00-\x1f\x7f]', " ", s)
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r'[\\/:*?"<>|]', "_", s)
    s = s.strip().rstrip(".")
    return s[:maxlen] or "untitled"


def fmt_iso(iso_str):
    if not iso_str:
        return "unknown"
    try:
        dt = datetime.fromisoformat(str(iso_str).replace("Z", "+00:00"))
        return dt.astimezone().strftime("%Y%m%d_%H%M%S")
    except Exception:
        return "unknown"


def extract_text(content):
    """Dialogue text from a message content.
    Claude Code content is either a bare string or an array of blocks:
    {type: text|tool_use|tool_result|thinking, text: ...}.
    Only `text` blocks are dialogue."""
    if not content:
        return ""
    if isinstance(content, str):
        return content.strip()
    parts = []
    for p in content:
        if isinstance(p, dict):
            if p.get("type") == "text":
                t = p.get("text", "")
                if t:
                    parts.append(t)
        elif isinstance(p, str) and p.strip():
            parts.append(p.strip())
    return "\n".join(parts).strip()


def find_session_files():
    """Session JSONL files only: skip memory/ dirs and history.jsonl."""
    found = []
    if not os.path.isdir(PROJECTS_DIR):
        return found
    for path in glob.glob(os.path.join(PROJECTS_DIR, "**", "*.jsonl"),
                          recursive=True):
        if os.sep + "memory" + os.sep in path:
            continue
        if os.path.basename(path) == "history.jsonl":
            continue
        found.append(path)
    return found


def parse_session(path):
    """Read one session file.

    The parent graph spans ALL event types: a dialogue event's
    parentUuid often points at a non-dialogue event (attachment /
    system / mode / ai-title ...), so the graph must be built over
    every event, while only dialogue events are exported.
    """
    events = []          # dialogue events in file order
    dialogue = {}        # uuid -> dialogue record
    parent = {}          # uuid -> parentUuid, over ALL events
    logical = {}         # uuid -> logicalParentUuid (compaction)
    all_uuids = set()
    session_id = None
    cwd = None
    first_ts = None
    title = None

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
            uuid = o.get("uuid")
            if uuid:
                all_uuids.add(uuid)
                parent[uuid] = o.get("parentUuid")
                if o.get("logicalParentUuid"):
                    logical[uuid] = o.get("logicalParentUuid")
            if t == "ai-title" and o.get("aiTitle"):
                title = o.get("aiTitle")     # latest wins
            if t not in ("user", "assistant"):
                continue
            msg = o.get("message") or {}
            role = msg.get("role")
            if role not in ("user", "assistant"):
                continue
            # compaction artifact: the harness-written summary that
            # replaces pre-compaction history in the live view
            if o.get("isCompactSummary"):
                continue
            text = extract_text(msg.get("content"))
            if not text:
                continue
            # harness command echoes (/compact, local-command), not
            # human input
            if text.startswith("<local-command-caveat>") or \
               text.startswith("<command-name>"):
                continue
            if session_id is None:
                session_id = o.get("sessionId")
            if cwd is None:
                cwd = o.get("cwd")
            if first_ts is None:
                first_ts = o.get("timestamp")
            rec = {
                "uuid": uuid,
                "role": role,
                "text": text,
                "parent": o.get("parentUuid"),
                "sidechain": bool(o.get("isSidechain")),
                "ts": o.get("timestamp"),
            }
            events.append(rec)
            dialogue[uuid] = rec
    return {
        "events": events,
        "dialogue": dialogue,
        "parent": parent,
        "logical": logical,
        "all_uuids": all_uuids,
        "session_id": session_id,
        "cwd": cwd,
        "first_ts": first_ts,
        "title": title,
    }


def _ts_key(rec, idx):
    """Sort key: latest timestamp wins; file order breaks ties."""
    ts = rec.get("ts") or ""
    return (ts, idx)


def main_branch(data, include_sidechains=False):
    """Reconstruct the LIVE (main) branch.

    The live tip is the eligible event with the latest
    `timestamp` (a fork's new branch always carries later
    timestamps than the branch it forked from); file order
    breaks ties. Walking parentUuid from there yields the
    main branch. Forked side branches are dropped.

    Sidechains (isSidechain=true, subagent conversations)
    are separate trees; they are skipped unless
    include_sidechains, in which case they are appended in
    file order after the main chain.
    """
    parent = data["parent"]
    logical = data["logical"]
    dialogue = data["dialogue"]
    events = data["events"]
    if not events:
        return []

    main = [r for r in events if not r["sidechain"]]
    pool = events if include_sidechains else main
    if not pool:
        return []

    # live tip = latest timestamp among eligible dialogue events
    tip_rec = max(pool, key=lambda r: _ts_key(r, events.index(r)))

    chain = []
    seen = set()
    cur = tip_rec["uuid"]
    while cur and cur not in seen:
        seen.add(cur)
        rec = dialogue.get(cur)
        if rec is not None and (include_sidechains or not rec["sidechain"]):
            chain.append(cur)
        p = parent.get(cur)
        if not p:
            # compact_boundary: parentUuid is null but the pre-
            # compaction tail is reachable via logicalParentUuid
            p = logical.get(cur)
        if not p or p not in parent:
            break
        cur = p
    chain.reverse()

    if include_sidechains:
        # append subagent trees in file order (they hang off
        # main-branch nodes via parentUuid)
        in_chain = set(chain)
        for r in events:
            if r["sidechain"] and r["uuid"] not in in_chain:
                chain.append(r["uuid"])
    return chain


def export_session(path, out_dir, all_branches=False,
                   include_sidechains=False):
    data = parse_session(path)
    events = data["events"]
    if not events:
        return data["session_id"], None, 0

    if all_branches:
        chain = [r["uuid"] for r in events
                 if include_sidechains or not r["sidechain"]]
    else:
        chain = main_branch(data, include_sidechains)

    lines_out = []
    for uuid in chain:
        rec = data["dialogue"][uuid]
        lines_out.append(json.dumps(
            {"role": rec["role"], "content": rec["text"]},
            ensure_ascii=False))
    if not lines_out:
        return data["session_id"], None, 0

    # title: ai-title event > first user message text
    title = data["title"]
    if not title:
        for rec in events:
            if rec["role"] == "user" and not rec["sidechain"]:
                title = rec["text"]
                break
    title = safe(title) or safe(data["session_id"] or "untitled")

    ts_str = fmt_iso(data["first_ts"])
    slug = safe(os.path.basename(data["cwd"]) if data["cwd"]
                else os.path.basename(os.path.dirname(path))) or "unknown"
    out_sub = os.path.join(out_dir, "claude_chat_jsonl", slug)
    os.makedirs(out_sub, exist_ok=True)
    out_file = os.path.join(out_sub, f"{title}_{ts_str}.jsonl")

    # same-thread forks can share title+timestamp -> disambiguate
    if os.path.exists(out_file):
        out_file = os.path.join(
            out_sub, f"{title}_{ts_str}_{data['session_id'][:8]}.jsonl")

    with open(out_file, "w", encoding="utf-8") as f:
        f.write("\n".join(lines_out) + "\n")
    return data["session_id"], title, len(lines_out)


def main():
    ap = argparse.ArgumentParser(description="Export Claude Code sessions to unified JSONL.")
    ap.add_argument("--all-branches", action="store_true",
                    help="export every text message in file order (keeps "
                         "side branches). Default exports only the live "
                         "main branch.")
    ap.add_argument("--include-sidechains", action="store_true",
                    help="also export subagent (isSidechain=true) turns. "
                         "Default skips them.")
    args = ap.parse_args()

    shutil.rmtree(OUT_DIR, ignore_errors=True)
    print(f"CLAUDE_HOME = {CLAUDE_HOME}")
    print(f"Output      = {OUT_DIR}")
    mode = "all-branches (legacy)" if args.all_branches else "main branch (default)"
    print(f"Mode        = {mode}"
          + (", sidechains included" if args.include_sidechains else ""))
    print()

    files = find_session_files()
    print(f"Found {len(files)} session files under {PROJECTS_DIR}")
    if not files:
        print("No sessions found. Is CLAUDE_CONFIG_DIR correct?")
        sys.exit(1)
    print()

    total = 0
    ok = 0
    empty = 0
    for i, path in enumerate(sorted(files), 1):
        sid, title, n = export_session(
            path, os.getcwd(),
            all_branches=args.all_branches,
            include_sidechains=args.include_sidechains)
        label = safe(title or sid or "unknown", 40)
        if n > 0:
            ok += 1
            total += n
            print(f"  {i:3d}/{len(files)}  {label:42s}  {n:5d} lines")
        else:
            empty += 1
            print(f"  {i:3d}/{len(files)}  {label:42s}  (no dialogue)")

    print()
    print(f"Done: {ok} sessions exported, {empty} empty, {total} dialogue lines")
    print(f"Output: {OUT_DIR}")


if __name__ == "__main__":
    main()
