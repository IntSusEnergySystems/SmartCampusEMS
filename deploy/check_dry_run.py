#!/usr/bin/env python3
"""Validate rsync --dry-run --itemize-changes output for Pi parity checks (B6).

Allowed lines:
  - deletions (*deleting <path>) except under src/, config/, scripts/*.py,
    and requirements.txt;
  - new files deploy/{assemble.sh,push_pi.sh,push_server.sh,check_dry_run.py};
  - changed files ending in .md (B1 placeholders);
  - directory-only lines (e.g. cd+++++++++, .d..t......).

Any other line exits with code 1.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

NEW_DEPLOY_FILES = {
    "deploy/assemble.sh",
    "deploy/push_pi.sh",
    "deploy/push_server.sh",
    "deploy/check_dry_run.py",
}

_DIR_ONLY_RE = re.compile(r"^[c.>]d[a-zA-Z0-9.+]{9}$")
_NEW_FILE_RE = re.compile(r"^[>c<]f\+{9}$")
_CHANGED_FILE_RE = re.compile(r"^[>c<]f[a-zA-Z0-9.+]{9}$")


def is_protected_delete(path: str) -> bool:
    p = path.lstrip("./")
    if p.startswith("src/") or p.startswith("config/"):
        return True
    if p == "requirements.txt":
        return True
    if p.startswith("scripts/") and p.endswith(".py"):
        return True
    return False


def check_lines(lines: list[str]) -> list[str]:
    """Return list of disallowed lines."""
    bad: list[str] = []
    for raw in lines:
        line = raw.rstrip("\n")
        if not line.strip():
            continue
        if line.startswith("*deleting "):
            rel = line[len("*deleting "):].strip()
            if is_protected_delete(rel):
                bad.append(line)
            continue
        parts = line.split(None, 1)
        if len(parts) < 2:
            bad.append(line)
            continue
        flags, rel = parts[0], parts[1].lstrip("./")
        if _DIR_ONLY_RE.match(flags):
            continue
        if _NEW_FILE_RE.match(flags) and rel in NEW_DEPLOY_FILES:
            continue
        if _CHANGED_FILE_RE.match(flags) and rel.endswith(".md"):
            continue
        bad.append(line)
    return bad


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: check_dry_run.py <rsync-dry-run-file>", file=sys.stderr)
        return 1
    path = Path(sys.argv[1])
    bad = check_lines(path.read_text(encoding="utf-8").splitlines())
    if bad:
        print(f"FAIL: {len(bad)} disallowed rsync change(s):", file=sys.stderr)
        for line in bad:
            print(f"  {line}", file=sys.stderr)
        return 1
    print("check_dry_run: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
