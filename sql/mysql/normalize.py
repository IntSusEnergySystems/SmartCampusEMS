#!/usr/bin/env python3
"""Normalise a mysqldump --no-data --triggers output for deterministic diffs.

Rules (ROADMAP.md, step B3), in order:
  1. Drop lines starting with '--', and lines that are a whole
     '/*!NNNNN SET ... */;' statement (header/footer session settings).
  2. Unwrap remaining version comments and keep their content
     ('/*!50003 CREATE*/ /*!50017 DEFINER=...*/ /*!50003 TRIGGER ... */'
      becomes 'CREATE DEFINER=... TRIGGER ...').
  3. Remove DEFINER=`...`@`...` clauses and ' AUTO_INCREMENT=<n>' table options.
  4. Collapse runs of blank lines and strip trailing spaces.
"""
from __future__ import annotations

import re
import sys

_VERSION_SET_LINE = re.compile(r"^\s*/\*!\d{5}\s+SET\b.*;\s*$")
_VERSION_COMMENT = re.compile(r"/\*!\d{5}\s?(.*?)\*/", re.DOTALL)
_DEFINER = re.compile(r"\s*DEFINER=`[^`]*`@`[^`]*`\s*")
_AUTO_INCREMENT = re.compile(r"\s+AUTO_INCREMENT=\d+")


def normalize_sql(text: str) -> str:
    # 1. Drop '--' comment lines and whole '/*!NNNNN SET ... */;' lines.
    kept: list[str] = []
    for line in text.splitlines():
        if line.lstrip().startswith("--"):
            continue
        if _VERSION_SET_LINE.match(line):
            continue
        kept.append(line)
    out = "\n".join(kept)

    # 2. Unwrap remaining version comments, keeping their content.
    out = _VERSION_COMMENT.sub(lambda m: m.group(1), out)

    # 3. Remove DEFINER=`...`@`...` clauses and AUTO_INCREMENT=<n> table options.
    out = _DEFINER.sub(" ", out)
    out = _AUTO_INCREMENT.sub("", out)

    # 4. Strip trailing spaces and collapse runs of blank lines.
    lines: list[str] = []
    prev_blank = True
    for line in out.splitlines():
        stripped = line.rstrip()
        if stripped == "":
            if not prev_blank:
                lines.append("")
            prev_blank = True
        else:
            lines.append(stripped)
            prev_blank = False
    while lines and lines[-1] == "":
        lines.pop()
    return ("\n".join(lines) + "\n") if lines else ""


def main() -> int:
    if len(sys.argv) == 2:
        with open(sys.argv[1], encoding="utf-8") as fh:
            data = fh.read()
    elif len(sys.argv) == 1:
        data = sys.stdin.read()
    else:
        print("usage: normalize.py [dump.sql]", file=sys.stderr)
        return 1
    sys.stdout.write(normalize_sql(data))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
