#!/usr/bin/env bash
# Generic MySQL migration runner (ROADMAP.md, step B3).
#
# Usage:
#   sql/mysql/apply.sh --dir <migrations dir> --stamps <stamp dir> \
#                      --defaults-file <mysql option file> --database <name> [--dry-run]
#
# Exit codes:
#   0  success (all already applied, or all pending applied)
#   1  usage or execution error (stops at first error without stamping)
#   2  --dry-run found at least one migration that would apply
set -euo pipefail

mig_dir=""
stamp_dir=""
defaults_file=""
database=""
dry_run=0

while [ $# -gt 0 ]; do
  case "$1" in
    --dir)
      [ $# -ge 2 ] || { echo "missing value for --dir" >&2; exit 1; }
      mig_dir="$2"; shift 2 ;;
    --stamps)
      [ $# -ge 2 ] || { echo "missing value for --stamps" >&2; exit 1; }
      stamp_dir="$2"; shift 2 ;;
    --defaults-file)
      [ $# -ge 2 ] || { echo "missing value for --defaults-file" >&2; exit 1; }
      defaults_file="$2"; shift 2 ;;
    --database)
      [ $# -ge 2 ] || { echo "missing value for --database" >&2; exit 1; }
      database="$2"; shift 2 ;;
    --dry-run)
      dry_run=1; shift ;;
    *)
      echo "unknown argument: $1" >&2
      exit 1 ;;
  esac
done

if [ -z "$mig_dir" ] || [ -z "$stamp_dir" ] || [ -z "$defaults_file" ] || [ -z "$database" ]; then
  echo "usage: $0 --dir <dir> --stamps <dir> --defaults-file <file> --database <name> [--dry-run]" >&2
  exit 1
fi

[ -d "$mig_dir" ] && [ -r "$mig_dir" ] && [ -x "$mig_dir" ] \
  || { echo "migrations directory not found or not readable: $mig_dir" >&2; exit 1; }
[ -f "$defaults_file" ] || { echo "defaults file not found: $defaults_file" >&2; exit 1; }
# The stamp directory must exist: a mistyped path would otherwise make every
# migration look new (dry run) or be applied again (real run). Create it by
# hand for a new installation.
[ -d "$stamp_dir" ] || { echo "stamp directory not found: $stamp_dir (create it for a new installation)" >&2; exit 1; }
if [ "$dry_run" -eq 0 ] && [ ! -w "$stamp_dir" ]; then
  echo "stamp directory not writable: $stamp_dir" >&2
  exit 1
fi

# List the migrations first, so that a failing find stops the script
# (inside a process substitution its failure would go unnoticed).
listing="$(find "$mig_dir" -maxdepth 1 \( -type f -o -type l \) -name '*.sql' -printf '%f\n')" \
  || { echo "cannot list $mig_dir" >&2; exit 1; }
listing="$(printf '%s\n' "$listing" | LC_ALL=C sort)"
if [ -z "$listing" ]; then
  echo "warning: no *.sql file in $mig_dir" >&2
fi

would_apply=0

while IFS= read -r base; do
  [ -n "$base" ] || continue
  sql_file="${mig_dir}/${base}"
  stamp_file="${stamp_dir}/${base}.done"
  if [ -e "$stamp_file" ]; then
    echo "already applied: ${base}"
    continue
  fi
  if [ "$dry_run" -eq 1 ]; then
    echo "would apply: ${base}"
    would_apply=1
  else
    echo "applying: ${base}"
    if ! mysql --defaults-extra-file="$defaults_file" "$database" < "$sql_file"; then
      echo "failed: ${base}" >&2
      exit 1
    fi
    : > "$stamp_file"
    echo "applied: ${base}"
  fi
done <<< "$listing"

if [ "$dry_run" -eq 1 ] && [ "$would_apply" -eq 1 ]; then
  exit 2
fi
exit 0
