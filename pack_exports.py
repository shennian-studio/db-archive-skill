#!/usr/bin/env python3
"""Pack each tool's exported chat JSONL into a timestamped archive.

Convention (matches existing omp/omp_chat_jsonl_20261225.tar.gz):
    {tool_dir}/{tool}_chat_jsonl_{YYYYMMDD}.{ext}

Discovery: every tool subdirectory containing a `{tool}_chat_jsonl/` output
directory is picked up automatically (trae, hermes, qq-phone, opencode, crush,
picoclaw, dsh, omp, pi).

Usage:
    python3 pack_exports.py                     # pack all, tar.gz, today
    python3 pack_exports.py --tools dsh opencode
    python3 pack_exports.py --format 7z
    python3 pack_exports.py --format zip --date 20260809
    python3 pack_exports.py --dry-run
"""
import argparse
import datetime
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
TOOLS = ["trae", "hermes", "qq-phone", "opencode", "crush", "picoclaw",
         "dsh", "omp", "pi"]
FORMATS = ("tar.gz", "targz", "zip", "7z")


def find_export_dirs(tool):
    """Return [(tool_dir, export_dir)] for one tool."""
    tool_dir = os.path.join(ROOT, tool)
    if not os.path.isdir(tool_dir):
        return []
    out = []
    for name in sorted(os.listdir(tool_dir)):
        if name.endswith("_chat_jsonl") and \
                os.path.isdir(os.path.join(tool_dir, name)):
            out.append((tool_dir, os.path.join(tool_dir, name)))
    return out


def pack(tool, export_dir, out_dir, fmt, date_str, dry_run):
    base = f"{tool}_chat_jsonl_{date_str}"
    if fmt == "tar.gz":
        name, cmd = base + ".tar.gz", ["tar", "-czf"]
    elif fmt == "targz":
        name, cmd = base + ".targz", ["tar", "-czf"]
    elif fmt == "zip":
        name, cmd = base + ".zip", ["zip", "-qr"]
    else:  # 7z
        name, cmd = base + ".7z", ["7z", "a", "-t7z"]

    out_path = os.path.join(out_dir, name)
    if dry_run:
        print(f"  [dry-run] {out_path}")
        return out_path

    if os.path.exists(out_path):
        os.remove(out_path)
    src = os.path.basename(export_dir)
    if fmt in ("tar.gz", "targz"):
        cmd += [out_path, "-C", os.path.dirname(export_dir), src]
    elif fmt == "zip":
        cmd += [out_path, src]
        subprocess.run(cmd, cwd=os.path.dirname(export_dir), check=True)
        return out_path
    else:
        cmd += [out_path, src]
    subprocess.run(cmd, cwd=os.path.dirname(export_dir), check=True)
    return out_path


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tools", nargs="*", default=TOOLS,
                    help="tools to pack (default: all)")
    ap.add_argument("--format", "-f", choices=FORMATS, default="tar.gz",
                    help="archive format (default: tar.gz)")
    ap.add_argument("--date", default=datetime.date.today().strftime("%Y%m%d"),
                    help="timestamp in the filename, YYYYMMDD (default: today)")
    ap.add_argument("--out-dir", default=None,
                    help="where to write archives (default: next to the export dir)")
    ap.add_argument("--paths", nargs="*", default=None,
                    help="explicit export dirs to pack (overrides discovery)")
    ap.add_argument("--dry-run", action="store_true", help="list only, do nothing")
    args = ap.parse_args()

    if not os.path.isdir(ROOT):
        sys.exit(f"project root not found: {ROOT}")

    packed = 0
    if args.paths:
        for p in args.paths:
            export_dir = os.path.abspath(p)
            tool = os.path.basename(export_dir).replace("_chat_jsonl", "")
            if not os.path.isdir(export_dir):
                print(f"  skip (not a dir): {export_dir}")
                continue
            out_dir = args.out_dir or os.path.dirname(export_dir)
            os.makedirs(out_dir, exist_ok=True)
            path = pack(tool, export_dir, out_dir, args.format, args.date,
                        args.dry_run)
            if not args.dry_run:
                size = os.path.getsize(path) / 1024 / 1024
                print(f"  {os.path.relpath(path, ROOT)}  ({size:.2f} MB)")
            packed += 1
    else:
        for tool in args.tools:
            for tool_dir, export_dir in find_export_dirs(tool):
                out_dir = args.out_dir or tool_dir
                os.makedirs(out_dir, exist_ok=True)
                path = pack(tool, export_dir, out_dir, args.format, args.date,
                            args.dry_run)
                if not args.dry_run:
                    size = os.path.getsize(path) / 1024 / 1024
                    print(f"  {os.path.relpath(path, ROOT)}  ({size:.2f} MB)")
                packed += 1

    if not packed:
        print("No *chat_jsonl export directories found. "
              "Run each tool's exporter first (e.g. cd dsh && python3 export_dsh.py).")
        sys.exit(1)
    print(f"\nPacked {packed} archive(s) [{args.format}, {args.date}]"
          + (" [dry-run]" if args.dry_run else ""))


if __name__ == "__main__":
    main()
