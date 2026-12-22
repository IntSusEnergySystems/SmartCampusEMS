#!/usr/bin/env bash
# Rsync EMS/ from the developer workstation to the Pi, then restart the collector.
#
# Usage (from repo root or anywhere):
#   EMS/deploy/sync_pi.sh
#
# Environment:
#   SC_PI=<ssh host>              SSH host or alias of the Pi (required)
#   SC_PI_DIR=/home/pi/smartcampus  install root on the Pi
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

SC_PI="${SC_PI:?set SC_PI to the SSH host of the Pi}"
SC_PI_DIR="${SC_PI_DIR:-/home/pi/smartcampus}"

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "ERROR: required command not found: $1" >&2
    exit 1
  }
}

require_cmd rsync
require_cmd ssh

echo "==> Rsync EMS/ to ${SC_PI}:${SC_PI_DIR}/EMS/"
rsync -avz --delete \
  --exclude='config/config.yaml' \
  --exclude='config/*.local.yaml' \
  --exclude='data/' \
  --exclude='.requirements.sha256' \
  --exclude='__pycache__/' \
  --exclude='*.pyc' \
  "${REPO_ROOT}/EMS/" "${SC_PI}:${SC_PI_DIR}/EMS/"

echo "==> Post-sync update on Pi"
ssh "${SC_PI}" "bash ${SC_PI_DIR}/EMS/deploy/update.sh"
