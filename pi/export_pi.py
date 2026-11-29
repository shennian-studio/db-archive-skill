#!/usr/bin/env python3
"""pi-coding-agent (@earendil-works/pi-coding-agent) chat export — sessions JSONL -> unified JSONL.

NOTE: pi-coding-agent is a SEPARATE tool from omp (@oh-my-pi). It has its own data home
(~/.pi), its own package (@earendil-works/pi-coding-agent), and a different message schema.
Do NOT conflate with omp/export_omp.py (which reads ~/.omp and filters on message.attribution).

Data sources (all read-only, never mutates the live data):
  Sessions:  {PI_HOME}/agent/sessions/**/*.jsonl   (one event-stream file per session)
  Titles:    {PI_HOME}/agent/pi-web-session-index.json -> info.firstMessage (best effort)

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
import json, os, re, shutil, sys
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


def export_session(path, out_dir, titles_db):
    session_id = None
    created_iso = None
    ws_slug = None
    lines_out = []

    # errors="replace": tolerate corrupt/injected bytes in a single session file
    # (e.g. a Windows-copied session with a null-byte run + GBK fragment) instead
    # of crashing the whole archive run.
    for line in open(path, encoding="utf-8", errors="replace"):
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
        elif t == "message":
            msg = o.get("message", {})
            role = msg.get("role")
            if role == "user":
                # pi has NO attribution field: every role=user message is real user input.
                text = extract_text(msg.get("content"))
                if not text:
                    continue
                lines_out.append(json.dumps({"role": "user", "content": text}, ensure_ascii=False))
            elif role == "assistant":
                # only text parts; thinking / toolCall / image are not dialogue.
                text = extract_text(msg.get("content"))
                if not text:
                    continue
                lines_out.append(json.dumps({"role": "assistant", "content": text}, ensure_ascii=False))
            # toolResult / system / other roles: skip

    if not lines_out:
        return session_id, None, 0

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

    return session_id, title, len(lines_out)


def main():
    shutil.rmtree(OUT_DIR, ignore_errors=True)
    print(f"PI_HOME = {PI_HOME}")
    print(f"Output  = {OUT_DIR}")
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
    for i, path in enumerate(sorted(files), 1):
        sid, title, n = export_session(path, os.getcwd(), titles_db)
        label = safe(title or sid or "unknown", 40)
        if n > 0:
            ok += 1
            total += n
            print(f"  {i:3d}/{len(files)}  {label:42s}  {n:5d} lines")
        else:
            empty += 1
            print(f"  {i:3d}/{len(files)}  {label:42s}  (no user/assistant text)")

    print()
    print(f"Done: {ok} sessions exported, {empty} empty, {total} total dialogue lines")
    print(f"Output: {OUT_DIR}")


if __name__ == "__main__":
    main()
