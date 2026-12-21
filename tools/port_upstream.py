#!/usr/bin/env python3
"""Port one smartcampus commit into SmartCampusEMS using tools/import_manifest.tsv.

Usage:
    python3 tools/port_upstream.py <smartcampus-repo> <commit>
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "tools" / "import_manifest.tsv"


def load_source_map() -> dict[str, str]:
    mapping: dict[str, str] = {}
    for line in MANIFEST.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        cols = line.split("\t")
        if len(cols) >= 2:
            dest, source = cols[0], cols[1]
            mapping[source] = dest
    return mapping


def rewrite_diff_paths(diff: str, source: str, dest: str) -> str:
    out: list[str] = []
    for line in diff.splitlines(keepends=True):
        if line.startswith(f"diff --git a/{source} b/{source}"):
            out.append(f"diff --git a/{dest} b/{dest}\n")
        elif line.startswith(f"--- a/{source}"):
            out.append(f"--- a/{dest}\n")
        elif line.startswith(f"+++ b/{source}"):
            out.append(f"+++ b/{dest}\n")
        else:
            out.append(line)
    return "".join(out)


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: port_upstream.py <smartcampus-repo> <commit>", file=sys.stderr)
        return 1
    sc_repo = sys.argv[1]
    commit = sys.argv[2]
    src_map = load_source_map()

    files_out = subprocess.check_output(
        ["git", "-C", sc_repo, "diff-tree", "--no-commit-id", "--name-only", "-r", commit],
        text=True,
    )
    files = [f for f in files_out.splitlines() if f]
    if not files:
        print(f"no files changed in {commit}")
        return 0

    rc = 0
    for source in files:
        dest = src_map.get(source)
        if dest is None:
            print(f"NOT IMPORTED: {source}")
            continue
        diff = subprocess.check_output(
            ["git", "-C", sc_repo, "diff", f"{commit}^", commit, "--", source],
            text=True,
        )
        rewritten = rewrite_diff_paths(diff, source, dest)
        proc = subprocess.run(
            ["git", "-C", str(ROOT), "apply", "--reject", "-"],
            input=rewritten,
            text=True,
            capture_output=True,
        )
        if proc.returncode == 0:
            print(f"ported: {dest}")
        else:
            print(f"REJECTED: {dest}")
            if proc.stderr.strip():
                print(proc.stderr.strip(), file=sys.stderr)
            rc = 1
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
