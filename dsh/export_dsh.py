#!/usr/bin/env python3
"""DSH (DeepSeek Harness) chat export — zstd JSONL sessions -> unified JSONL.

Data source:  ~/.dsh/sessions/{workspace-slug}/{session-id}/session.v4.jsonl.zstd
Token stats:  ~/.dsh/storages/session_projcache/sessions/{session_id}.json
Title:        session/title event in event stream, or projcache rows.title

Sub-agent detection (from the `session` event of each stream):
  origin == "subagent"  /  delegationDepth >= 1  /  parentSession set
  -> this session is a spawned sub-agent, not a top-level human conversation.
Extra context: `subagent/descriptor` event (provider spawn|fork, label, model).

Sub-agent sessions are excluded by default (--subagents include to keep them).

Filter rules (noise out, dialogue in):
  user/message:   only source.kind == "user"  (skip runtime-context, skill-catalog,
                  time-context, compact-checkpoint, tool-jobs, model-selection,
                  user-approval, and any other injected kind)
  user/message with source.kind == "agent-message": skipped by default
                  (--include-agent-messages to keep, they are agent->agent relays)
  assistant/message: always include
  system/message, developer/message, compaction/summary, tool/call, tool/result,
  step/start, step/end, turn/start, turn/end, agent/inbox/spliced, etc.: skip

Output:  {out_dir}/dsh_chat_jsonl/{workspace_slug}/{title}_{YYYYmmdd_HHMMSS}.jsonl
         Each line: {"role": "user"|"assistant", "content": "..."}
         Plus {out_dir}/dsh_chat_jsonl/_manifest.json with per-session metadata
         (origin, delegationDepth, parentSession, sub-agent label/model, tokens).
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime

HOME = os.path.expanduser("~")
DSH_HOME = os.environ.get("DSH_HOME", os.path.join(HOME, ".dsh"))
SESSIONS_DIR = os.path.join(DSH_HOME, "sessions")
PROJCACHE_DIR = os.path.join(DSH_HOME, "storages", "session_projcache", "sessions")
DEFAULT_OUT_DIR = os.path.join(os.getcwd(), "dsh_chat_jsonl")

# decompression commands tried in order (zstd CLI preferred, then aliases)
ZSTD_CMDS = (
    ["zstd", "-d", "-c"],
    ["zstdcat"],
    ["unzstd", "-c"],
    ["zcat"],  # last resort: only works if zcat is zstd's, not gzip's
)

# ---- helpers -----------------------------------------------------------

def safe(s, maxlen=80):
    s = re.sub(r'[\\/:*?"<>|]', "_", s)
    s = s.strip().rstrip(".")
    return s[:maxlen] or "untitled"

def fmt_ts(ms):
    """Millisecond epoch -> YYYYmmdd_HHMMSS. Returns 'unknown' on failure."""
    if not ms:
        return "unknown"
    try:
        return datetime.fromtimestamp(ms / 1000).strftime("%Y%m%d_%H%M%S")
    except Exception:
        return "unknown"

def read_zstd_jsonl(path):
    """Yield parsed JSON lines from a zstd JSONL file."""
    data = None
    for cmd in ZSTD_CMDS:
        proc = subprocess.run(cmd + [path], capture_output=True)
        if proc.returncode == 0:
            data = proc.stdout
            break
    if data is None:
        print(f"  WARN: cannot decompress {path}")
        return
    for line in data.decode("utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            yield json.loads(line)
        except json.JSONDecodeError:
            continue

def extract_text_from_content(content):
    """Extract text from a content array. Returns '' if no text part."""
    if not content or not isinstance(content, list):
        return ""
    parts = []
    for p in content:
        if not isinstance(p, dict):
            continue
        if p.get("type") == "text":
            t = p.get("text", "")
            if t:
                parts.append(t)
    return "\n".join(parts).strip()

def load_projcache(session_id):
    """Load token usage + title from projcache JSON (optional)."""
    if not session_id:
        return None, None, None
    path = os.path.join(PROJCACHE_DIR, f"{session_id}.json")
    if not os.path.isfile(path):
        return None, None, None
    try:
        with open(path, "r", encoding="utf-8") as f:
            o = json.load(f)
        rec = o.get("record", {})
        rows = rec.get("rows", {})
        # tokenUsage
        tu = rows.get("tokenUsage", {})
        tu_val = tu.get("val", {}) if isinstance(tu, dict) else {}
        # title
        title = None
        t = rows.get("title", "")
        if isinstance(t, dict):
            title = t.get("val", None)
        elif isinstance(t, str):
            title = t
        # sessionStats
        stats = rows.get("sessionStats", {})
        stats_val = stats.get("val", {}) if isinstance(stats, dict) else {}
        return tu_val, title, stats_val
    except Exception:
        return None, None, None

# ---- session identity (sub-agent detection) ----------------------------

def identity_from_session_event(o):
    """Extract identity fields from a `session` event (top-level fields)."""
    origin = o.get("origin")
    depth = o.get("delegationDepth", 0)
    parent = o.get("parentSession")
    is_sub = bool(origin == "subagent" or depth or parent)
    return {
        "session_id": o.get("id", ""),
        "origin": origin,
        "delegation_depth": depth,
        "parent_session": parent,
        "is_subagent": is_sub,
    }

def norm_parent(pid):
    """Strip the harness id prefix so `session-<uuid>` / `automation-<uuid>`
    can be matched against bare session ids / directory names."""
    if not pid:
        return pid
    for pre in ("session-", "automation-"):
        if pid.startswith(pre):
            return pid[len(pre):]
    return pid

def subagent_descriptor_from_event(o):
    d = o.get("data", {})
    if not isinstance(d, dict):
        return None
    return {
        "label": d.get("label"),
        "mode": d.get("mode"),
        "provider": d.get("provider"),
        "agent_provider": d.get("agentProvider"),
        "agent_model": d.get("agentModel"),
    }

# ---- main export -------------------------------------------------------

def find_session_files():
    """Find all session.v4.jsonl.zstd files under SESSIONS_DIR."""
    found = []
    if not os.path.isdir(SESSIONS_DIR):
        return found
    for root, dirs, files in os.walk(SESSIONS_DIR):
        for fn in files:
            if fn == "session.v4.jsonl.zstd":
                found.append(os.path.join(root, fn))
    return found

def export_session(path, out_dir, include_agent_messages):
    """Export one session file.

    Returns (info, lines) where info is the metadata dict and lines is the
    list of exported dialogue lines (empty => nothing to write).
    """
    session_meta = None
    title = None
    lines_out = []
    token_usage = None
    session_stats = None
    sub_desc = None
    ident = {}

    for o in read_zstd_jsonl(path):
        t = o.get("type", "")

        if t == "session":
            session_meta = o
            ident = identity_from_session_event(o)

        elif t == "session/title":
            d = o.get("data", {})
            src = d.get("source", {})
            # prefer provider-generated title over fallback
            if src.get("kind") == "provider" or title is None:
                title = d.get("title")

        elif t == "subagent/descriptor":
            sub_desc = subagent_descriptor_from_event(o)

        elif t == "user/message":
            data = o.get("data", {})
            src = data.get("source", {})
            kind = src.get("kind", "")
            if kind == "agent-message":
                if not include_agent_messages:
                    continue  # agent->agent relay, not human input
            elif kind != "user":
                continue  # skip injected noise
            text = extract_text_from_content(data.get("content"))
            if not text:
                continue
            lines_out.append(json.dumps(
                {"role": "user", "content": text}, ensure_ascii=False))

        elif t == "assistant/message":
            data = o.get("data", {})
            msg = data.get("message", {})
            text = extract_text_from_content(msg.get("content"))
            if not text:
                continue
            lines_out.append(json.dumps(
                {"role": "assistant", "content": text}, ensure_ascii=False))
            # skip other event types (system, developer, tool, compaction, etc.)

    # load projcache for token stats
    session_id = ident.get("session_id", "")
    if session_id:
        token_usage, pc_title, session_stats = load_projcache(session_id)

    created_ms = (session_meta or {}).get("createdAt")
    info = {
        "session_id": session_id,
        "title": title,
        "workspace_slug": safe(os.path.basename(os.path.dirname(
            os.path.dirname(path)))),
        "session_dir": safe(os.path.basename(os.path.dirname(path))),
        "created_at_ms": created_ms,
        "created_at": fmt_ts(created_ms),
        "origin": ident.get("origin"),
        "delegation_depth": ident.get("delegation_depth", 0),
        "parent_session": ident.get("parent_session"),
        "is_subagent": bool(ident.get("is_subagent")),
        "subagent": sub_desc,
        "line_count": len(lines_out),
        "token_usage": token_usage,
        "session_stats": session_stats,
        "source_file": path,
    }
    return info, lines_out

def session_out_name(info):
    """Base output name for one session (unique per session)."""
    return f"{safe(info['title'] or 'untitled')}_{info['created_at']}"

def write_session(info, lines, out_dir, used_names):
    """Write dialogue lines to the output tree. Returns the output path.

    Sub-agents are often spawned in batches that share the same title and
    the same creation second, so `{title}_{ts}` can collide and silently
    overwrite. Detect collisions and disambiguate with the session id.
    """
    out_sub = os.path.join(out_dir, info["workspace_slug"])
    os.makedirs(out_sub, exist_ok=True)
    stem = session_out_name(info)
    name = f"{stem}.jsonl"
    if name in used_names:
        sid = safe(info["session_id"] or info["session_dir"], 12)
        name = f"{stem}_{sid}.jsonl"
    used_names.add(name)
    out_file = os.path.join(out_sub, name)
    with open(out_file, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    info["out_file"] = out_file
    return out_file

def token_totals(tu):
    if not tu:
        return 0, 0
    totals = tu.get("totals", {}) if isinstance(tu, dict) else {}
    inp = totals.get("uncachedInputTokens", 0) + totals.get("cacheReadTokens", 0)
    out = totals.get("outputTokens", 0)
    return inp, out

def main():
    ap = argparse.ArgumentParser(description="Export DSH chat sessions to unified JSONL")
    ap.add_argument("--subagents", choices=["include", "exclude", "only"],
                    default="exclude",
                    help="how to treat sub-agent sessions (default: exclude)")
    ap.add_argument("--include-agent-messages", action="store_true",
                    help="also export source.kind == 'agent-message' user turns "
                         "(agent->agent relays, not human input)")
    ap.add_argument("--out-dir", default=DEFAULT_OUT_DIR,
                    help="output directory (default: ./dsh_chat_jsonl)")
    ap.add_argument("--forks", choices=["all", "longest"],
                    default="all",
                    help="how to treat forked sessions that share a "
                         "parent and a title (dsh re-spawns the same "
                         "sub-agent task, leaving near-duplicate "
                         "sessions). 'all' keeps every fork (default); "
                         "'longest' keeps only the fork with the most "
                         "dialogue lines and drops the side branches")
    args = ap.parse_args()

    out_dir = os.path.abspath(args.out_dir)
    shutil.rmtree(out_dir, ignore_errors=True)
    os.makedirs(out_dir, exist_ok=True)

    print(f"DSH_HOME = {DSH_HOME}")
    print(f"Output   = {out_dir}")
    print(f"Subagents= {args.subagents}")
    print()

    files = find_session_files()
    print(f"Found {len(files)} session files under {SESSIONS_DIR}")
    if not files:
        print("No sessions found. Is DSH_HOME correct?")
        sys.exit(1)

    all_parsed = []
    for i, path in enumerate(sorted(files), 1):
        info, lines = export_session(path, out_dir, args.include_agent_messages)
        all_parsed.append((info, lines))

    # ---- fork detection + selection --------------------------------
    # A fork group = sessions sharing the same parentSession AND the
    # same title (dsh re-spawns the same sub-agent task, which leaves
    # near-duplicate sessions). Main sessions (no parent) are never
    # grouped together, so different top-level chats with the same
    # title are NOT treated as forks.
    groups = {}
    for info, lines in all_parsed:
        parent = info.get("parent_session")
        if not parent:
            continue
        groups.setdefault((parent, info.get("title")), []).append((info, lines))

    fork_groups = 0
    fork_dropped = 0
    fork_report = []
    keep_ids = None
    if args.forks == "longest":
        # start from everything, then remove the losing forks
        keep_ids = {info["session_id"] for info, _lines in all_parsed}
        for key, members in groups.items():
            if len(members) < 2:
                continue
            fork_groups += 1
            winner = max(
                members,
                key=lambda m: (m[0]["line_count"],
                               -(m[0].get("created_at_ms") or 0)))
            keep_ids.add(winner[0]["session_id"])
            dropped = [m for m in members if m[0] is not winner[0]]
            for d in dropped:
                keep_ids.discard(d[0]["session_id"])
            fork_dropped += len(dropped)
            fork_report.append({
                "parent_session": key[0],
                "title": key[1],
                "kept": winner[0]["session_id"],
                "kept_lines": winner[0]["line_count"],
                "dropped": [
                    {"session_id": d[0]["session_id"],
                     "line_count": d[0]["line_count"],
                     "created_at": d[0].get("created_at")}
                    for d in dropped],
            })
        print()
        print(f"Forks: {fork_groups} group(s), "
              f"{fork_dropped} side branch(es) dropped (--forks=longest)")
    else:
        for key, members in groups.items():
            if len(members) > 1:
                fork_groups += 1
                fork_report.append({
                    "parent_session": key[0],
                    "title": key[1],
                    "members": [
                        {"session_id": m[0]["session_id"],
                         "line_count": m[0]["line_count"],
                         "created_at": m[0].get("created_at")}
                        for m in members],
                })
        if fork_groups:
            print()
            print(f"Forks detected: {fork_groups} group(s) "
                  f"(--forks=all, nothing dropped)")

    # ---- subagent filter + fork selection --------------------------
    candidates = []
    skipped_sub = 0
    skipped_main = 0
    for info, lines in all_parsed:
        is_sub = info["is_subagent"]
        if args.subagents == "exclude" and is_sub:
            skipped_sub += 1
            continue
        if args.subagents == "only" and not is_sub:
            skipped_main += 1
            continue
        if keep_ids is not None and info["session_id"] not in keep_ids:
            continue
        candidates.append((info, lines))
        label = safe(info["title"] or info["session_id"] or "unknown", 40)
        tag = "sub-agent" if is_sub else "main     "
        parent = info["parent_session"] or ""
        parent_short = f" (parent {norm_parent(parent)})" if parent else ""
        n = info["line_count"]
        if n > 0:
            inp, out = token_totals(info["token_usage"])
            tu_str = f"  [tokens: in={inp} out={out}]" if inp or out else ""
            print(f"  {i:2d}/{len(files)} [{tag}] {label:40s} {n:4d} lines"
                  f"{parent_short}{tu_str}")
        else:
            print(f"  {i:2d}/{len(files)} [{tag}] {label:40s} (empty — "
                  f"no user/assistant text){parent_short}")

    records = []
    used_names = set()
    for info, lines in candidates:
        if lines:
            write_session(info, lines, out_dir, used_names)
        records.append(info)

    # resolve parent titles for the manifest
    by_id = {}
    for r in records:
        sid = r["session_id"]
        if sid:
            by_id[sid] = r
        by_id.setdefault(safe(os.path.basename(os.path.dirname(r["source_file"]))), r)
    for r in records:
        p = r.get("parent_session")
        if not p:
            r["parent_resolved"] = False
            continue
        cand = by_id.get(p) or by_id.get(norm_parent(p))
        if cand:
            r["parent_resolved"] = True
            r["parent_title"] = cand["title"]
        else:
            r["parent_resolved"] = False

    main_n = sum(1 for r in records if not r["is_subagent"])
    sub_n = sum(1 for r in records if r["is_subagent"])
    with_lines = sum(1 for r in records if r["line_count"] > 0)
    empty_n = len(records) - with_lines
    total_lines = sum(r["line_count"] for r in records)

    manifest = {
        "dsh_home": DSH_HOME,
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "subagents": args.subagents,
        "forks": args.forks,
        "fork_groups": fork_groups,
        "fork_report": fork_report,
        "totals": {
            "sessions_found": len(files),
            "sessions_exported": with_lines,
            "sessions_empty": empty_n,
            "main_sessions": main_n,
            "subagent_sessions": sub_n,
            "skipped_subagents": skipped_sub,
            "skipped_main": skipped_main,
            "fork_side_branches_dropped": fork_dropped,
            "dialogue_lines": total_lines,
        },
        "sessions": records,
    }
    with open(os.path.join(out_dir, "_manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)

    print()
    print(f"Done: {with_lines} sessions exported ({main_n} main, "
          f"{sub_n} sub-agent), {empty_n} empty, "
          f"{skipped_sub + skipped_main} skipped by filter, "
          f"{fork_dropped} fork side branch(es) dropped, "
          f"{total_lines} dialogue lines")
    print(f"Manifest: {os.path.join(out_dir, '_manifest.json')}")
    print(f"Output:   {out_dir}")

if __name__ == "__main__":
    main()
