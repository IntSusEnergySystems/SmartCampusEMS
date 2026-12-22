#!/usr/bin/env python3
"""No function longer than 80 lines in the collector modules (ROADMAP R1 step 3).

Counts from ``def`` to the last line, docstring included.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

MAX_LINES = 80
PACKAGE = Path(__file__).resolve().parents[1] / "src" / "smartcampus_ems"
MODULES = ("collector", "scheduler", "command_handler", "publisher", "readings",
           "setpoint_hold", "alerts")


def too_long(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [f"{path.name}:{n.lineno} {n.name}: {n.end_lineno - n.lineno + 1} lines"
            for n in ast.walk(tree)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            and n.end_lineno - n.lineno + 1 > MAX_LINES]


def main() -> int:
    found = [line for name in MODULES for line in too_long(PACKAGE / f"{name}.py")]
    for line in found:
        print(line)
    print(f"check_sizes: {len(found)} function(s) over {MAX_LINES} lines")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
