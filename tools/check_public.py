#!/usr/bin/env python3
"""Scan this repository for things that must not be published.

This repository is PUBLIC. Run this before every push (CI runs it too):

    python3 tools/check_public.py            # exit 1 on any FAIL finding
    python3 tools/check_public.py --warn     # also list WARN findings
    python3 tools/check_public.py --strict   # exit 1 also on any WARN not allowlisted
                                             # (CI and pushes, from ROADMAP step B1 on)

FAIL = a secret (password, key, token, password hash). Never push with one.
WARN = private infrastructure (server names, SSH logins, tunnel ports). The
owner decides once which of these may stay (ROADMAP.md, step B1); accepted
lines are listed in tools/public_allowlist.txt as "path:text-fragment".

Known secrets (e.g. the control-page password) are NEVER written in this
repository, not even as a search pattern. They are read from a private file,
one literal per line, outside the repository:
    $EMS_SECRETS_FILE, default ~/.config/smartcampus-ems/known_secrets.txt
Without that file the scan still runs, with the generic patterns only.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALLOWLIST = ROOT / "tools" / "public_allowlist.txt"
SECRETS_FILE = Path(os.environ.get(
    "EMS_SECRETS_FILE", Path.home() / ".config" / "smartcampus-ems" / "known_secrets.txt"))

FAIL = [
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("htpasswd hash", re.compile(r"\$apr1\$|\$2[aby]\$\d\d\$")),
    ("GitHub token", re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}")),
    ("AWS key", re.compile(r"AKIA[0-9A-Z]{16}")),
    # YAML/INI/PHP assignments of a literal password that is not a placeholder
    ("literal password", re.compile(
        r"""(?ix)\b(pass|password|passwd)\b['"]?\s*(=>|=|:)\s*['"](?!\s*['"])"""
        r"""(?!YOUR_|<|\$|change|changeme|secret\b|xxx|\.\.\.)[^'"\s]{4,}['"]""")),
]

CREDENTIAL_CONTEXT = re.compile(r"(?i)pass|apr1|login|admin|auth|credential|secret|htpasswd")

WARN = [
    ("SSH login", re.compile(r"\b[a-z][a-z0-9_-]*@[a-z0-9.-]+\.(?:eu|be|com|org)\b")),
    ("private server", re.compile(r"\b(labothap|negawatt|tunnel)\.squoilin\.eu\b")),
    ("Pi host alias", re.compile(r"\b(rlabo|luhan|pi52)(-root)?\b", re.I)),
    ("home path", re.compile(r"/home/(sylvain|smartcampus)\b")),
]

BINARY_SUFFIXES = {".gz", ".png", ".jpg", ".jpeg", ".pdf", ".zip", ".sqlite"}


def tracked_and_new_files() -> list[Path]:
    out = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "--cached", "--others", "--exclude-standard"],
        check=True, capture_output=True, text=True,
    ).stdout
    return [ROOT / p for p in out.splitlines() if p]


def load_allowlist() -> list[tuple[str, str]]:
    if not ALLOWLIST.is_file():
        return []
    items = []
    for line in ALLOWLIST.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and ":" in line:
            path, frag = line.split(":", 1)
            items.append((path.strip(), frag.strip()))
    return items


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--warn", action="store_true", help="also print WARN findings")
    ap.add_argument("--strict", action="store_true",
                    help="print WARN findings and fail on any that is not allowlisted")
    args = ap.parse_args()
    if args.strict:
        args.warn = True
    allow = load_allowlist()
    known = []
    if SECRETS_FILE.is_file():
        known = [w.strip() for w in SECRETS_FILE.read_text(encoding="utf-8").splitlines()
                 if w.strip() and not w.startswith("#")]
    else:
        print(f"note: {SECRETS_FILE} not found: known secrets not checked")
    fails = warns = 0
    for path in tracked_and_new_files():
        rel = path.relative_to(ROOT).as_posix()
        if path.suffix in BINARY_SUFFIXES or not path.is_file() or rel in ("tools/check_public.py", "tools/public_allowlist.txt"):
            continue
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except UnicodeDecodeError:
            continue
        for n, line in enumerate(lines, 1):
            if any(rel == p and frag in line for p, frag in allow):
                continue
            for secret in known:
                # A secret that is also an ordinary word (today the control-page
                # password equals the server name) only counts on a line that
                # talks about credentials. Rotate such passwords (ROADMAP B1).
                if re.search(rf"(?<![A-Za-z0-9.]){re.escape(secret)}(?![A-Za-z0-9])(?!\.squoilin)", line) \
                        and CREDENTIAL_CONTEXT.search(line):
                    fails += 1
                    print(f"FAIL known secret: {rel}:{n}")
            for label, rx in FAIL:
                if rx.search(line):
                    fails += 1
                    print(f"FAIL {label}: {rel}:{n}: {line.strip()[:120]}")
            if args.warn:
                for label, rx in WARN:
                    if rx.search(line):
                        warns += 1
                        print(f"WARN {label}: {rel}:{n}: {line.strip()[:120]}")
    print(f"check_public: {fails} FAIL, {warns if args.warn else 'not listed'} WARN")
    return 1 if fails or (args.strict and warns) else 0


if __name__ == "__main__":
    sys.exit(main())
