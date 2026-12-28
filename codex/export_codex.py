#!/usr/bin/env python3
"""OpenAI Codex CLI chat export — rollout JSONL -> unified JSONL.

Codex (the OpenAI Codex CLI, `codex` / `codex-tui`) stores each logical
thread as one or more "rollout" files under

    {CODEX_HOME}/sessions/YYYY/MM/DD/rollout-{ts}-{thread}[_page].jsonl

Key structure facts (verified against real data):

  - Each file is a JSONL *event stream*. Events: {timestamp, ordinal,
    type, payload}.
  - `type` is one of: session_meta / response_item / event_msg /
    token_usage_record / turn_context / world_state / compacted.
  - Dialogue lives in `response_item` events whose payload.type ==
    "message", with payload.role (user|assistant|developer) and
    payload.content[] parts of type input_text (user) / output_text
    (assistant).
  - **A thread is paginated across files**: session_meta carries
    `history_base.thread_id` pointing at the previous page's file.
    A file whose name has the `_page` suffix is a continuation page;
    the suffix is that page's own thread id.
  - Branching is file-level: a branch page has history_base pointing
    at the page it forked from, and message ids do NOT overlap between
    pages (0 overlap measured).
  - Harness-injected user turns carry
    `internal_chat_message_metadata_passthrough.content_item_kinds ==
    ["environments.environment_context"]` (provenance.type == "harness")
    — these are not human input.
  - `compacted` events mark context compaction; they carry no dialogue.

So the export is:

  1. Scan every rollout file, read session_meta (session_id,
     history_base.thread_id, timestamp, cwd).
  2. Key each page by its filename suffix (or the bare thread id when
     there is no suffix).
  3. Find the TIP pages (pages that no other page names as its
     history_base) — each tip is one complete conversation view.
  4. For each tip, walk history_base links back to the root, then
     concatenate messages root->tip (dedup by message id).
  5. Keep role user/assistant, drop developer, drop harness
     environment_context turns, drop empty text.

Output:  {cwd}/codex_chat_jsonl/{workspace_slug}/{title}_{YYYYmmdd_HHMMSS}.jsonl
         Each line: {"role": "user"|"assistant", "content": "..."}

Read-only: rollout files and session_index.jsonl are only read.
"""
import argparse
import glob
import json
import os
import re
import shutil
import sys
from datetime import datetime

CODEX_HOME = os.environ.get("CODEX_HOME", os.path.expanduser("~/.codex"))
SESSIONS_GLOB = os.path.join(CODEX_HOME, "sessions", "**", "*.jsonl")
SESSION_INDEX = os.path.join(CODEX_HOME, "session_index.jsonl")
OUT_DIR = os.path.join(os.getcwd(), "codex_chat_jsonl")

ROLLOUT_RE = re.compile(
    r"rollout-[\dT-]+-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-"
    r"[0-9a-f]{4}-[0-9a-f]{12})(?:_([0-9a-f]{8}-[0-9a-f]{4}-"
    r"[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}))?\.jsonl$"
)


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
    """Dialogue text from a message content array.
    Codex parts: {type: input_text|output_text, text} (also tolerate
    the generic {type: text} and bare strings)."""
    if not content:
        return ""
    if isinstance(content, str):
        return content.strip()
    parts = []
    for p in content:
        if isinstance(p, dict):
            if p.get("type") in ("input_text", "output_text", "text"):
                t = p.get("text", "")
                if t:
                    parts.append(t)
        elif isinstance(p, str) and p.strip():
            parts.append(p.strip())
    return "\n".join(parts).strip()


def is_harness_turn(payload):
    """True for codex-injected user turns (environment_context etc.),
    which are not human input."""
    meta = payload.get("internal_chat_message_metadata_passthrough") or {}
    kinds = meta.get("content_item_kinds") or []
    if kinds and all(k != "user.text" for k in kinds):
        return True
    for c in meta.get("content_item_metadata") or []:
        prov = c.get("provenance") or {}
        if prov.get("type") == "harness":
            return True
    return False


def parse_page(path):
    """Read one rollout file. Returns dict with page_key, session_id,
    base (history_base.thread_id), timestamp, cwd, messages[]."""
    base = os.path.basename(path)
    m = ROLLOUT_RE.search(base)
    thread_id = m.group(1) if m else None
    page_id = m.group(2) or thread_id

    session_id = None
    base_id = None
    ts = None
    cwd = None
    messages = []

    # errors="replace": tolerate stray bytes the same way pi/omp do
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
            p = o.get("payload") or {}
            if t == "session_meta":
                if session_id is None:
                    session_id = p.get("session_id") or thread_id
                    base_id = (p.get("history_base") or {}).get("thread_id")
                    ts = o.get("timestamp") or p.get("timestamp")
                    cwd = p.get("cwd")
            elif t == "response_item" and p.get("type") == "message":
                role = p.get("role")
                if role not in ("user", "assistant"):
                    continue          # developer / system turns
                if role == "user" and is_harness_turn(p):
                    continue          # environment_context & friends
                text = extract_text(p.get("content"))
                if not text:
                    continue
                messages.append({
                    "id": p.get("id"),
                    "role": role,
                    "text": text,
                    "ts": o.get("timestamp"),
                })
    return {
        "page_key": page_id,
        "thread_id": thread_id,
        "session_id": session_id,
        "base": base_id,
        "ts": ts,
        "cwd": cwd,
        "messages": messages,
        "path": path,
    }


def load_titles():
    """session_index.jsonl -> {thread_id: thread_name}. Sparse; missing ok."""
    titles = {}
    if not os.path.isfile(SESSION_INDEX):
        return titles
    try:
        for line in open(SESSION_INDEX, encoding="utf-8", errors="replace"):
            line = line.strip()
            if not line:
                continue
            try:
                o = json.loads(line)
            except json.JSONDecodeError:
                continue
            tid = o.get("id")
            name = o.get("thread_name")
            if tid and name:
                titles[tid] = name
    except OSError:
        pass
    return titles


def chain_pages(pages, tip_key):
    """Walk history_base links from a tip back to the root.
    Returns page keys root->tip. Cycle-safe."""
    chain = []
    seen = set()
    cur = tip_key
    while cur and cur in pages and cur not in seen:
        seen.add(cur)
        chain.append(cur)
        cur = pages[cur]["base"]
    chain.reverse()
    return chain


def export_thread(pages, tip_key, titles_db, out_dir):
    chain = chain_pages(pages, tip_key)
    lines_out = []
    seen_ids = set()
    first_ts = None
    cwd = None
    session_id = None
    for key in chain:
        pg = pages[key]
        if not first_ts:
            first_ts = pg["ts"]
        if not cwd:
            cwd = pg["cwd"]
        if not session_id:
            session_id = pg["session_id"] or pg["thread_id"]
        for m in pg["messages"]:
            mid = m["id"]
            if mid and mid in seen_ids:
                continue          # same message carried over a page boundary
            if mid:
                seen_ids.add(mid)
            lines_out.append(json.dumps(
                {"role": m["role"], "content": m["text"]},
                ensure_ascii=False))
    if not lines_out:
        return None, 0, len(chain)

    # title: session_index thread_name > cwd > session id
    title = titles_db.get(session_id) or titles_db.get(tip_key)
    if not title:
        title = cwd or session_id or "untitled"
    title = safe(title)

    ts_str = fmt_iso(first_ts)
    slug = safe(os.path.basename(cwd) if cwd else "unknown") or "unknown"
    out_sub = os.path.join(out_dir, "codex_chat_jsonl", slug)
    os.makedirs(out_sub, exist_ok=True)
    out_file = os.path.join(out_sub, f"{title}_{ts_str}.jsonl")
    # Two branches of the same thread can share a title AND a first
    # timestamp -> they would overwrite each other. Disambiguate with the
    # tip page id.
    if os.path.exists(out_file):
        out_file = os.path.join(
            out_sub, f"{title}_{ts_str}_{tip_key[:8]}.jsonl")
    with open(out_file, "w", encoding="utf-8") as f:
        f.write("\n".join(lines_out) + "\n")
    return out_file, len(lines_out), len(chain)


def main():
    ap = argparse.ArgumentParser(description="Export Codex CLI rollout sessions to unified JSONL.")
    ap.add_argument("--standalone", action="store_true",
                    help="export each rollout file on its own (no history_base "
                         "stitching). Default stitches paginated/branched pages "
                         "into one transcript per thread tip.")
    args = ap.parse_args()

    shutil.rmtree(OUT_DIR, ignore_errors=True)
    print(f"CODEX_HOME = {CODEX_HOME}")
    print(f"Output     = {OUT_DIR}")
    print(f"Mode       = {'standalone pages' if args.standalone else 'stitched thread tips'}")
    print()

    paths = sorted(glob.glob(SESSIONS_GLOB, recursive=True))
    paths = [p for p in paths if ROLLOUT_RE.search(os.path.basename(p))]
    print(f"Found {len(paths)} rollout files under {os.path.dirname(SESSIONS_GLOB)}")
    if not paths:
        print("No rollout files found. Is CODEX_HOME correct?")
        sys.exit(1)

    pages = {}
    for p in paths:
        pg = parse_page(p)
        if pg["page_key"]:
            pages[pg["page_key"]] = pg
    print(f"Parsed {len(pages)} pages")

    titles_db = load_titles()
    print(f"Loaded {len(titles_db)} titles from session_index.jsonl")
    print()

    if args.standalone:
        tips = list(pages)
    else:
        bases = {pg["base"] for pg in pages.values() if pg["base"]}
        tips = [k for k in pages if k not in bases]
    print(f"Exporting {len(tips)} thread tip(s)")
    print()

    total = 0
    ok = 0
    empty = 0
    stitched = 0
    for i, tip in enumerate(sorted(tips), 1):
        out_file, n, depth = export_thread(pages, tip, titles_db, os.getcwd())
        if n > 0:
            ok += 1
            total += n
            if depth > 1:
                stitched += 1
            label = safe(pages[tip]["session_id"] or tip, 40)
            print(f"  {i:3d}/{len(tips)}  {label:42s}  {n:5d} lines"
                  f"  ({depth} page{'s' if depth > 1 else ''})")
        else:
            empty += 1
            print(f"  {i:3d}/{len(tips)}  {safe(tip, 40):42s}  (no dialogue)")

    print()
    print(f"Done: {ok} conversations exported, {empty} empty, {total} dialogue lines")
    if not args.standalone:
        print(f"Stitched from multiple pages: {stitched}")
    print(f"Output: {OUT_DIR}")


if __name__ == "__main__":
    main()
