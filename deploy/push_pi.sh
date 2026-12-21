#!/usr/bin/env bash
# Push an assembled EMS/ tree to an edge Pi and run deploy/update.sh.
#
# Usage:
#   deploy/push_pi.sh <out dir> <ssh host> <pi dir> [--dry-run]
set -euo pipefail

if [ $# -lt 3 ] || [ $# -gt 4 ]; then
  echo "usage: $0 <out dir> <ssh host> <pi dir> [--dry-run]" >&2
  exit 1
fi

OUT_DIR="$1"
SSH_HOST="$2"
PI_DIR="$3"
DRY_RUN=0

if [ $# -eq 4 ]; then
  if [ "$4" = "--dry-run" ]; then
    DRY_RUN=1
  else
    echo "ERROR: unknown option: $4" >&2
    exit 1
  fi
fi

[ -d "${OUT_DIR}/EMS" ] || { echo "ERROR: missing ${OUT_DIR}/EMS" >&2; exit 1; }

RSYNC_OPTS=(
  -az --delete --checksum
  --exclude='config/config.yaml'
  --exclude='config/*.local.yaml'
  --exclude='data/'
  --exclude='.requirements.sha256'
  --exclude='__pycache__/'
  --exclude='*.pyc'
)

if [ "$DRY_RUN" -eq 1 ]; then
  rsync "${RSYNC_OPTS[@]}" --dry-run --itemize-changes \
    "${OUT_DIR}/EMS/" "${SSH_HOST}:${PI_DIR}/EMS/"
  exit 0
fi

echo "==> Rsync EMS/ to ${SSH_HOST}:${PI_DIR}/EMS/"
rsync "${RSYNC_OPTS[@]}" "${OUT_DIR}/EMS/" "${SSH_HOST}:${PI_DIR}/EMS/"

echo "==> Post-sync update on ${SSH_HOST}"
ssh "${SSH_HOST}" "bash ${PI_DIR}/EMS/deploy/update.sh"
