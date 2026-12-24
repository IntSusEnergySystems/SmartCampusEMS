#!/usr/bin/env python3
"""Check the output of `push_pi.sh --dry-run` before anything is copied to a Pi.

Usage:
  check_dry_run.py <file> [--mode parity|deploy] [--expect PATH ...]

The file must end with the sentinel line that `push_pi.sh --dry-run` prints
after rsync succeeded (SENTINEL below). A file without it (ssh or rsync
failed, output truncated, wrong file) fails: an empty file never passes.

Lines that never change file content are always accepted:
  - attribute-only lines (`.f..t......`, `.d...p.....`, `.L....og...`):
    same content, only time, permission or owner differ;
  - directory lines (`cd+++++++++ dir/`, `.d..t...... dir/`).

Deletions (`*deleting path`) are refused under `src/` and `config/`, for
`scripts/*.py` and for `requirements.txt` (code or site files the Pi runs, or
a file that exists only on the Pi). Other deletions are accepted: the Pis hold
files they never run. The same holds for
`cannot delete non-empty directory: path` messages.

Mode `parity` (default, before a deployment: docs/releasing.md): content changes are refused,
except
  - new files deploy/{assemble.sh,push_pi.sh,push_server.sh,check_dry_run.py};
  - files whose name ends in .md;
  - every path given with --expect (new or changed), e.g. the files a release
    changes on purpose.
Mode `deploy` (used by `push_pi.sh` before a real push): content changes and
new files are accepted; only the refused deletions above fail.

Exit code 0 when every line is accepted, 1 otherwise.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

SENTINEL = "# push_pi: dry-run complete"

NEW_DEPLOY_FILES = {
    "deploy/assemble.sh",
    "deploy/push_pi.sh",
    "deploy/push_server.sh",
    "deploy/check_dry_run.py",
}

# rsync --itemize-changes: 11 characters YXcstpoguax, then a space, then the path.
_ITEM_RE = re.compile(r"^([<>ch.])([fdLDS])([a-zA-Z0-9.+ ?]{9}) (.+)$")
_NON_EMPTY_RE = re.compile(r"^cannot delete non-empty directory: (.+)$")


def _rel(path: str) -> str:
    p = path.strip()
    while p.startswith("./"):
        p = p[2:]
    return p


def is_protected(path: str) -> bool:
    p = _rel(path).rstrip("/")
    if p in ("src", "config") or p.startswith("src/") or p.startswith("config/"):
        return True
    if p == "requirements.txt":
        return True
    if p.startswith("scripts/") and p.endswith(".py"):
        return True
    return False


# Kept for callers of the first version.
is_protected_delete = is_protected


def check_lines(lines: list[str], mode: str = "parity",
                expect: set[str] | None = None, require_sentinel: bool = False) -> list[str]:
    """Return the refused lines (an empty list means OK)."""
    expected = {_rel(p) for p in (expect or set())}
    bad: list[str] = []
    seen_sentinel = False
    for raw in lines:
        line = raw.rstrip("\n")
        if not line.strip():
            continue
        if line == SENTINEL:
            seen_sentinel = True
            continue
        if seen_sentinel:
            bad.append(f"{line}   <- after the sentinel")
            continue
        if line.startswith("*deleting "):
            if is_protected(line[len("*deleting "):]):
                bad.append(line)
            continue
        m = _NON_EMPTY_RE.match(line)
        if m:
            if is_protected(m.group(1)):
                bad.append(line)
            continue
        m = _ITEM_RE.match(line)
        if not m:
            bad.append(line)
            continue
        update, kind, attrs, path = m.groups()
        rel = _rel(path)
        if update == ".":
            continue                      # attributes only: same content
        if kind == "d":
            continue                      # a directory is created or touched
        if mode == "deploy":
            continue
        if rel in expected:
            continue
        if attrs.startswith("+") and rel in NEW_DEPLOY_FILES:
            continue
        if kind == "f" and rel.endswith(".md"):
            continue
        bad.append(line)
    if require_sentinel and not seen_sentinel:
        bad.append(f"missing final line {SENTINEL!r}: the dry run did not complete")
    return bad


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("file")
    ap.add_argument("--mode", choices=("parity", "deploy"), default="parity")
    ap.add_argument("--expect", action="append", default=[], metavar="PATH",
                    help="path (relative to EMS/) allowed to be new or changed; repeatable")
    args = ap.parse_args(argv)
    path = Path(args.file)
    if not path.is_file():
        print(f"FAIL: {path} not found", file=sys.stderr)
        return 1
    bad = check_lines(path.read_text(encoding="utf-8", errors="replace").splitlines(),
                      mode=args.mode, expect=set(args.expect), require_sentinel=True)
    if bad:
        print(f"FAIL: {len(bad)} refused line(s) in {path} (mode {args.mode}):", file=sys.stderr)
        for line in bad:
            print(f"  {line}", file=sys.stderr)
        return 1
    print(f"check_dry_run: OK ({path}, mode {args.mode})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
