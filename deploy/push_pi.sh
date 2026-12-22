#!/usr/bin/env bash
# Push an assembled EMS/ tree to an edge Pi and run deploy/update.sh there.
#
# Usage:
#   deploy/push_pi.sh <out dir> <ssh host> <pi dir> [--dry-run]
#
# --dry-run   rsync --dry-run --itemize-changes only. Prints the itemized
#             lines, then the sentinel line of check_dry_run.py if rsync
#             succeeded. Check the output with check_dry_run.py (parity mode,
#             with --expect for the files the release changes on purpose).
# (default)   real push. A dry run comes first and is checked with
#             `check_dry_run.py --mode deploy`: the push is refused if it would
#             delete code or site files on the Pi (src/, config/, scripts/*.py,
#             requirements.txt), e.g. a config file that exists only there.
#             Then rsync, then <pi dir>/EMS/deploy/update.sh on the Pi.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SENTINEL="# push_pi: dry-run complete"

usage() {
  echo "usage: $0 <out dir> <ssh host> <pi dir> [--dry-run]" >&2
  exit 1
}

[ $# -ge 3 ] && [ $# -le 4 ] || usage
OUT_DIR="$1"; SSH_HOST="$2"; PI_DIR="$3"
DRY_RUN=0
if [ $# -eq 4 ]; then
  [ "$4" = "--dry-run" ] || { echo "ERROR: unknown option: $4" >&2; usage; }
  DRY_RUN=1
fi

[ -d "${OUT_DIR}/EMS/src" ] || { echo "ERROR: ${OUT_DIR}/EMS/src missing: not an assembled tree" >&2; exit 1; }

RSYNC_OPTS=(
  -az --delete --checksum
  --exclude='config/config.yaml'
  --exclude='config/*.local.yaml'
  --exclude='data/'
  --exclude='.requirements.sha256'
  --exclude='__pycache__/'
  --exclude='*.pyc'
)

# Dry run to standard output; the sentinel only when rsync succeeded.
dry_run() {
  local rc=0
  rsync "${RSYNC_OPTS[@]}" --dry-run --itemize-changes \
    "${OUT_DIR}/EMS/" "${SSH_HOST}:${PI_DIR}/EMS/" || rc=$?
  if [ "$rc" -ne 0 ]; then
    echo "ERROR: rsync dry run to ${SSH_HOST} failed (exit ${rc})" >&2
    return "$rc"
  fi
  echo "${SENTINEL}"
}

if [ "$DRY_RUN" -eq 1 ]; then
  dry_run
  exit 0
fi

CHECK_FILE="$(mktemp)"
trap 'rm -f "${CHECK_FILE}"' EXIT
echo "==> Checking what the push would change on ${SSH_HOST}"
dry_run > "${CHECK_FILE}"
python3 "${SCRIPT_DIR}/check_dry_run.py" "${CHECK_FILE}" --mode deploy || {
  echo "ERROR: push to ${SSH_HOST} refused (lines above); nothing was copied" >&2
  exit 1
}

echo "==> Rsync EMS/ to ${SSH_HOST}:${PI_DIR}/EMS/"
rsync "${RSYNC_OPTS[@]}" "${OUT_DIR}/EMS/" "${SSH_HOST}:${PI_DIR}/EMS/"

echo "==> Post-sync update on ${SSH_HOST}"
ssh "${SSH_HOST}" "bash ${PI_DIR}/EMS/deploy/update.sh"
