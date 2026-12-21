#!/usr/bin/env bash
# Compare or deploy server/bridge.py and server/rollup.py to the bridge directory.
#
# Usage:
#   deploy/push_server.sh <ssh host> <bridge dir> [--check]
#
# Never restarts the bridge service itself; prints the root restart command.
set -euo pipefail

if [ $# -lt 2 ] || [ $# -gt 3 ]; then
  echo "usage: $0 <ssh host> <bridge dir> [--check]" >&2
  exit 1
fi

SSH_HOST="$1"
BRIDGE_DIR="$2"
CHECK_ONLY=0

if [ $# -eq 3 ]; then
  if [ "$3" = "--check" ]; then
    CHECK_ONLY=1
  else
    echo "ERROR: unknown option: $3" >&2
    exit 1
  fi
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
FILES=("bridge.py" "rollup.py")

changed=()
for f in "${FILES[@]}"; do
  local_file="${REPO_ROOT}/server/${f}"
  [ -f "$local_file" ] || { echo "ERROR: missing $local_file" >&2; exit 1; }
  local_md5="$(md5sum "$local_file" | awk '{print $1}')"
  remote_md5="$(ssh "$SSH_HOST" "md5sum '${BRIDGE_DIR}/${f}' 2>/dev/null || echo 'MISSING'" | awk '{print $1}')"
  if [ "$local_md5" != "$remote_md5" ]; then
    changed+=("$f")
    echo "DIFF: ${f} local=${local_md5} remote=${remote_md5}"
  fi
done

if [ ${#changed[@]} -eq 0 ]; then
  echo "identical"
  exit 0
fi

if [ "$CHECK_ONLY" -eq 1 ]; then
  exit 1
fi

stamp="$(date +%Y%m%d-%H%M)"
for f in "${changed[@]}"; do
  echo "==> Backing up and deploying ${f}"
  ssh "$SSH_HOST" "if [ -f '${BRIDGE_DIR}/${f}' ]; then cp -p '${BRIDGE_DIR}/${f}' '${BRIDGE_DIR}/${f}.bak-${stamp}'; fi"
  scp "${REPO_ROOT}/server/${f}" "${SSH_HOST}:${BRIDGE_DIR}/${f}"
done

echo "Restart the bridge as root:"
echo "  systemctl restart smartcampus-ems-bridge"
