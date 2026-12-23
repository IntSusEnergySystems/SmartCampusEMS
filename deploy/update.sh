#!/usr/bin/env bash
# Run ON the Pi after rsync (normally invoked by deploy/push_pi.sh).
# Installs pip deps if requirements.txt changed, then restarts smartcampus-ems.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
EMS_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
REPO_ROOT="$(cd "${EMS_ROOT}/.." && pwd)"
VENV="${REPO_ROOT}/.venv"
SERVICE_NAME="smartcampus-ems"
REQ="${EMS_ROOT}/requirements.txt"
REQ_HASH="${EMS_ROOT}/.requirements.sha256"

NEW_HASH="$(sha256sum "${REQ}" | awk '{print $1}')"
OLD_HASH=""
if [[ -f "${REQ_HASH}" ]]; then
  OLD_HASH="$(cat "${REQ_HASH}")"
fi

if [[ "${NEW_HASH}" != "${OLD_HASH}" ]]; then
  echo "==> requirements.txt changed — pip install"
  "${VENV}/bin/pip" install -r "${REQ}"
  echo "${NEW_HASH}" > "${REQ_HASH}"
else
  echo "==> requirements unchanged"
fi

# data/override.yaml: the collector creates it at start from
# config/override.sample.<site>.yaml when it is missing (override.py). The old
# copy from config/override.sample.yaml failed (no such file) and stopped this
# script before the restart.
mkdir -p "${EMS_ROOT}/data"
if [[ ! -f "${EMS_ROOT}/data/override.yaml" ]]; then
  echo "==> data/override.yaml absent: the collector creates it from its site template"
fi

# Live console: ssh -t <pi> ems-top (needs `snapshot_path:` in config.yaml, docs/ems_top.md).
sudo ln -sfn "${EMS_ROOT}/scripts/ems-top" /usr/local/bin/ems-top

echo "==> Restarting ${SERVICE_NAME}"
sudo systemctl restart "${SERVICE_NAME}"
sudo systemctl status "${SERVICE_NAME}" --no-pager || true
