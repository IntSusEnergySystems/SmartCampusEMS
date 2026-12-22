#!/usr/bin/env python3
"""Port one smartcampus commit into SmartCampusEMS using tools/import_manifest.tsv.

Usage:
    python3 tools/port_upstream.py [--dry-run] [--repo PATH] [--manifest PATH] \\
        <smartcampus-repo> <commit>

For every file the commit changes upstream, prints exactly one line:

    ported: <dest>                  the change was applied here
    REJECTED: <dest>                some hunks did not apply; they are in <dest>.rej
                                    (apply them by hand, then delete the .rej)
    NOT IMPORTED: <source>          the upstream path is not in the manifest (a
                                    site file); a file ADDED upstream next to
                                    imported files is marked "(new file in an
                                    imported directory ...)": a new driver
                                    must not be left behind
    DELETED upstream: <dest>        deleted upstream; the local file is kept
                                    (a human decides)
    RENAMED upstream: <old> -> <new> (local: <dest>)
                                    renamed upstream; nothing ported (manual)
    REFUSED migration edit: <dest>  applied migrations are never edited
                                    (ROADMAP.md section 9): add a new migration

then a summary line. Exit code 0 when nothing needs a human: every file is
`ported` or a plain `NOT IMPORTED` site file; else 1. Merge commits are refused (exit 1): port
their individual commits instead. With --dry-run nothing is changed; the lines
say what would happen.

The upstream repository is only read, never modified.
"""
from __future__ import annotations

import argparse
import os
import posixpath
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "tools" / "import_manifest.tsv"

# Local destination of the migrations applied on the server: never edited once
# applied (ROADMAP.md section 9).
MIGRATIONS_DEST = "sql/mysql/migrations/"

PORTED = "ported"
REJECTED = "REJECTED"
NOT_IMPORTED = "NOT IMPORTED"
DELETED = "DELETED upstream"
RENAMED = "RENAMED upstream"
REFUSED_MIGRATION = "REFUSED migration edit"
OUTCOMES = (PORTED, REJECTED, NOT_IMPORTED, DELETED, RENAMED, REFUSED_MIGRATION)

# Options that make the diff independent of the user's git configuration.
GIT_DIFF_CONFIG = ["-c", "core.quotepath=off", "-c", "diff.suppressBlankEmpty=false"]
GIT_DIFF_OPTIONS = [
    "--binary", "--full-index", "--no-ext-diff", "--no-color", "--no-textconv",
    "--no-renames", "--unified=3", "--src-prefix=a/", "--dst-prefix=b/",
]
# Environment variables that would change what git reads or how it diffs.
GIT_ENV_DROP = ("GIT_DIFF_OPTS", "GIT_EXTERNAL_DIFF", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")


class PortError(Exception):
    """The port cannot run at all (bad repository, unknown commit, git failure)."""


@dataclass
class Change:
    """One file changed by the upstream commit (git diff-tree --name-status)."""

    status: str  # first letter of the git status: A, M, D, T, R, ...
    source: str  # upstream path (the new path for a rename)
    old_source: str | None = None  # old path for a rename


@dataclass
class Result:
    outcome: str  # one of OUTCOMES
    text: str  # printed after "<outcome>: "
    detail: str = ""  # printed on stderr
    attention: bool = False  # a NOT IMPORTED file a human must look at


def git(repo: Path, *args: str, input: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    """Run git in *repo*; output stays bytes."""
    env = {k: v for k, v in os.environ.items() if k not in GIT_ENV_DROP}
    return subprocess.run(["git", "-C", str(repo), *args], input=input, capture_output=True, env=env)


def git_out(repo: Path, *args: str) -> bytes:
    proc = git(repo, *args)
    if proc.returncode != 0:
        msg = os.fsdecode(proc.stderr).strip() or f"exit {proc.returncode}"
        raise PortError(f"git {' '.join(args)}: {msg}")
    return proc.stdout


def load_source_map(manifest: Path = MANIFEST) -> dict[str, str]:
    """Map upstream path (column `source`) to local path (column `dest`)."""
    mapping: dict[str, str] = {}
    for line in manifest.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        cols = line.split("\t")
        if len(cols) < 2 or (cols[0] == "dest" and cols[1] == "source"):
            continue
        mapping[cols[1]] = cols[0]
    return mapping


def is_migration(dest: str) -> bool:
    return dest.startswith(MIGRATIONS_DEST)


def resolve_commit(sc_repo: Path, commit: str) -> tuple[str, list[str]]:
    """Return (full id, parent ids) of *commit* in the upstream repository."""
    if commit.startswith("-"):
        raise PortError(f"not a commit: {commit}")
    proc = git(sc_repo, "rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}")
    if proc.returncode != 0:
        raise PortError(f"unknown commit in {sc_repo}: {commit}")
    full = proc.stdout.decode("ascii").strip()
    ids = git_out(sc_repo, "rev-list", "--parents", "-n1", full).decode("ascii").split()
    return ids[0], ids[1:]


def changed_files(sc_repo: Path, base: str, commit: str) -> list[Change]:
    """Files changed between *base* and *commit*, renames detected (-M)."""
    out = git_out(sc_repo, "-c", "core.quotepath=off", "diff-tree", "-r", "-z", "-M",
                  "--name-status", base, commit)
    fields = out.split(b"\0")
    if fields and fields[-1] == b"":
        fields.pop()
    changes: list[Change] = []
    i = 0
    while i < len(fields):
        status = fields[i].decode("ascii")[:1]
        if status in ("R", "C"):  # two paths: old, new
            old, new = os.fsdecode(fields[i + 1]), os.fsdecode(fields[i + 2])
            changes.append(Change(status, new, old))
            i += 3
        else:
            changes.append(Change(status, os.fsdecode(fields[i + 1])))
            i += 2
    return changes


def file_diff(sc_repo: Path, base: str, commit: str, source: str) -> bytes:
    """Diff of one upstream file, as bytes (CRLF and non-UTF-8 content kept)."""
    return git_out(sc_repo, *GIT_DIFF_CONFIG, "--literal-pathspecs", "diff", *GIT_DIFF_OPTIONS,
                   base, commit, "--", source)


_C_ESCAPES = {0x07: b"\\a", 0x08: b"\\b", 0x09: b"\\t", 0x0A: b"\\n", 0x0B: b"\\v",
              0x0C: b"\\f", 0x0D: b"\\r", 0x22: b'\\"', 0x5C: b"\\\\"}


def quote_path(path: bytes) -> bytes:
    """Quote a path in a diff header as git does with core.quotepath=off."""
    if not any(b in _C_ESCAPES or b < 0x20 or b == 0x7F for b in path):
        return path
    out = bytearray(b'"')
    for b in path:
        if b in _C_ESCAPES:
            out += _C_ESCAPES[b]
        elif b < 0x20 or b == 0x7F:
            out += b"\\%03o" % b
        else:
            out.append(b)
    out += b'"'
    return bytes(out)


def rewrite_diff_paths(diff: bytes, dest: str) -> bytes:
    """Rewrite the file names of a one-file git diff to *dest*.

    Only header lines are rewritten (from `diff --git` to the first hunk or
    binary patch), never content lines that happen to look like headers.
    """
    raw = os.fsencode(dest)
    a_name, b_name = quote_path(b"a/" + raw), quote_path(b"b/" + raw)
    tab = b"\t" if b" " in raw else b""  # as git writes it, for GNU patch
    out: list[bytes] = []
    in_header = False
    for line in diff.splitlines(keepends=True):
        if line.startswith(b"diff --git "):
            in_header = True
            line = b"diff --git " + a_name + b" " + b_name + b"\n"
        elif in_header:
            if line.startswith((b"@@", b"GIT binary patch", b"Binary files ")):
                in_header = False
            elif line.startswith(b"--- ") and line[4:].rstrip(b"\r\n") != b"/dev/null":
                line = b"--- " + a_name + tab + b"\n"
            elif line.startswith(b"+++ ") and line[4:].rstrip(b"\r\n") != b"/dev/null":
                line = b"+++ " + b_name + tab + b"\n"
        out.append(line)
    return b"".join(out)


def _mtime(path: Path) -> int | None:
    try:
        return path.stat().st_mtime_ns
    except FileNotFoundError:
        return None


def apply_diff(repo: Path, patch: bytes, dest: str, dry_run: bool) -> Result:
    """Apply *patch* in *repo* (git apply --reject), or only check it (dry run)."""
    rej = repo / f"{dest}.rej"
    rej_before = _mtime(rej)
    args = ["-c", "apply.ignoreWhitespace=no", "apply", "--whitespace=nowarn"]
    args.append("--check" if dry_run else "--reject")
    proc = git(repo, *args, "-", input=patch)
    if proc.returncode == 0:
        return Result(PORTED, dest)
    err = os.fsdecode(proc.stderr).strip()
    if dry_run:
        return Result(REJECTED, f"{dest} (dry run: does not apply cleanly)", err)
    rej_after = _mtime(rej)
    if rej_after is not None and rej_after != rej_before:
        return Result(REJECTED, dest, err)
    first = err.splitlines()[0] if err else "git apply failed"
    return Result(REJECTED, f"{dest} (no .rej: {first}; port it by hand)", err)


def imported_dirs(src_map: dict[str, str]) -> set[str]:
    """Upstream directories that hold at least one imported file."""
    return {posixpath.dirname(src) for src in src_map}


def port_change(sc_repo: Path, repo: Path, base: str, commit: str, change: Change,
                src_map: dict[str, str], dry_run: bool) -> Result:
    """Port one upstream file."""
    short = commit[:12]
    if change.status == "R":
        old, new = change.old_source or "", change.source
        dest = src_map.get(old) or src_map.get(new)
        if dest is None:
            return Result(NOT_IMPORTED, f"{new} (renamed upstream from {old})")
        if is_migration(dest):
            return Result(REFUSED_MIGRATION, f"{dest} (renamed upstream to {new})")
        return Result(RENAMED, f"{old} -> {new} (local: {dest})",
                      f"    see: git -C {sc_repo} show -M {short} -- {old} {new}")

    dest = src_map.get(change.source)
    deleted = change.status == "D"
    if dest is None:
        if change.status in ("A", "C") and posixpath.dirname(change.source) in imported_dirs(src_map):
            return Result(NOT_IMPORTED, change.source + " (new file in an imported directory: copy it"
                          " here and add it to the manifest, or confirm it is site-only)",
                          attention=True)
        return Result(NOT_IMPORTED, change.source + (" (deleted upstream)" if deleted else ""))
    if is_migration(dest):
        return Result(REFUSED_MIGRATION, dest + (" (deleted upstream)" if deleted else ""),
                      "    applied migrations are never edited: add a new one (ROADMAP.md section 9)")
    if deleted:
        return Result(DELETED, dest, f"    kept {dest}: remove it by hand if it should go")

    diff = file_diff(sc_repo, base, commit, change.source)
    if not diff:
        return Result(PORTED, f"{dest} (no content change)")
    return apply_diff(repo, rewrite_diff_paths(diff, dest), dest, dry_run)


def summary_line(counts: dict[str, int], dry_run: bool) -> str:
    total = sum(counts.values())
    parts = ", ".join(f"{counts[o]} {o}" for o in OUTCOMES if counts[o]) or "nothing to port"
    head = "summary (dry run, nothing changed)" if dry_run else "summary"
    return f"{head}: {total} file(s): {parts}"


def run(sc_repo: Path, commit: str, repo: Path, manifest: Path, dry_run: bool) -> int:
    if not repo.is_dir():
        raise PortError(f"no such directory: {repo}")
    top = git(sc_repo, "rev-parse", "--show-toplevel")
    if top.returncode != 0:
        raise PortError(f"not a git repository: {sc_repo}")
    sc_repo = Path(os.fsdecode(top.stdout.rstrip(b"\n")))
    full, parents = resolve_commit(sc_repo, commit)
    short = full[:12]
    if len(parents) > 1:
        print(f"REFUSED: {short} is a merge commit ({len(parents)} parents); nothing ported.\n"
              f"Port its individual commits instead, oldest first:\n"
              f"    git -C {sc_repo} log --reverse --no-merges --oneline {short}^1..{short}",
              file=sys.stderr)
        print(f"summary: merge commit {short} refused, nothing ported")
        return 1
    if parents:
        base = parents[0]
    else:  # root commit: compare with the empty tree
        base = git_out(sc_repo, "hash-object", "-t", "tree", os.devnull).decode("ascii").strip()

    src_map = load_source_map(manifest)
    changes = changed_files(sc_repo, base, full)
    counts = dict.fromkeys(OUTCOMES, 0)
    attention = 0
    if dry_run:
        print(f"dry run: nothing is changed in {repo}")
    if not changes:
        print(f"no files changed in {short}")
    for change in changes:
        result = port_change(sc_repo, repo, base, full, change, src_map, dry_run)
        counts[result.outcome] += 1
        attention += result.attention or result.outcome not in (PORTED, NOT_IMPORTED)
        print(f"{result.outcome}: {result.text}", flush=True)
        if result.detail:
            print(result.detail, file=sys.stderr, flush=True)
    print(summary_line(counts, dry_run))

    return 1 if attention else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Port one smartcampus commit into this repository (ROADMAP.md, step B7).")
    ap.add_argument("sc_repo", type=Path, help="smartcampus checkout (only read)")
    ap.add_argument("commit", help="upstream commit to port (not a merge commit)")
    ap.add_argument("--repo", type=Path, default=ROOT,
                    help="root of the repository to port into (default: this repository)")
    ap.add_argument("--manifest", type=Path, default=MANIFEST,
                    help="import manifest (default: tools/import_manifest.tsv)")
    ap.add_argument("--dry-run", action="store_true", help="print what would happen, change nothing")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    try:
        return run(args.sc_repo, args.commit, args.repo.resolve(), args.manifest, args.dry_run)
    except (PortError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
