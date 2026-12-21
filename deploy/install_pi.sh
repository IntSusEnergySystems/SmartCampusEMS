#!/usr/bin/env bash
# Idempotent Pi install for Smart Campus EMS.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
EMS_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
REPO_ROOT="$(cd "${EMS_ROOT}/.." && pwd)"
VENV="${REPO_ROOT}/.venv"
SERVICE_NAME="smartcampus-ems"
SERVICE_FILE="${EMS_ROOT}/deploy/smartcampus-ems.service"
INSTALLED_SERVICE="/etc/systemd/system/${SERVICE_NAME}.service"

echo "==> Smart Campus EMS install"
echo "    EMS root:  ${EMS_ROOT}"
echo "    Repo root: ${REPO_ROOT}"

if [[ ! -d "${VENV}" ]]; then
  echo "==> Creating venv at ${VENV}"
  python3 -m venv "${VENV}"
fi

echo "==> Installing Python dependencies"
"${VENV}/bin/pip" install -q -r "${EMS_ROOT}/requirements.txt"

CONFIG="${EMS_ROOT}/config/config.yaml"
if [[ ! -f "${CONFIG}" ]]; then
  echo "==> Creating config from sample (edit ${CONFIG} before production use)"
  cp "${EMS_ROOT}/config/config.sample.yaml" "${CONFIG}"
fi

mkdir -p "${EMS_ROOT}/data"

OVERRIDE="${EMS_ROOT}/data/override.yaml"
SAMPLE="${EMS_ROOT}/config/override.sample.yaml"
if [[ ! -f "${OVERRIDE}" ]]; then
  echo "==> Creating override file from template"
  cp "${SAMPLE}" "${OVERRIDE}"
fi

echo "==> Installing systemd unit"
TMP="$(mktemp)"
sed "s|REPO_ROOT|${REPO_ROOT}|g" "${SERVICE_FILE}" > "${TMP}"
sudo cp "${TMP}" "${INSTALLED_SERVICE}"
rm -f "${TMP}"

sudo systemctl daemon-reload
sudo systemctl enable "${SERVICE_NAME}"
sudo systemctl restart "${SERVICE_NAME}"

echo "==> Status:"
sudo systemctl status "${SERVICE_NAME}" --no-pager || true

echo "Done. Logs: journalctl -u ${SERVICE_NAME} -f"
