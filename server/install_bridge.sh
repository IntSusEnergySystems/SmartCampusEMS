#!/usr/bin/env bash
# install_bridge.sh — Python venv + systemd unit for smartcampus-ems-bridge
#
# Run as the user the bridge will run as (non-root), in the directory it will
# run from (this directory, copied there):
#   bash install_bridge.sh
#
# Root is only needed for the final systemctl enable/start step (marked below).
# If the whole script runs as root, name the service user: BRIDGE_USER=<user>.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

VENV_DIR="${SCRIPT_DIR}/.venv"
SERVICE_NAME="smartcampus-ems-bridge.service"
SERVICE_TEMPLATE="${SCRIPT_DIR}/${SERVICE_NAME}"
SERVICE_SRC="${SCRIPT_DIR}/${SERVICE_NAME}.local"      # generated below
SERVICE_DST="/etc/systemd/system/${SERVICE_NAME}"
CONFIG_FILE="${SCRIPT_DIR}/config.yaml"
SAMPLE_FILE="${SCRIPT_DIR}/config.sample.yaml"
BRIDGE_USER="${BRIDGE_USER:-$(id -un)}"

if [[ "${BRIDGE_USER}" == "root" ]]; then
  echo "ERROR: the bridge must not run as root; set BRIDGE_USER=<user>" >&2
  exit 1
fi

echo "=== Smart Campus EMS — bridge install ==="
echo "Directory: ${SCRIPT_DIR}"
echo

if [[ ! -f "${SAMPLE_FILE}" ]]; then
  echo "ERROR: missing ${SAMPLE_FILE}" >&2
  exit 1
fi

if [[ ! -f "${CONFIG_FILE}" ]]; then
  echo "[1/5] Creating config.yaml from sample (edit credentials before starting)..."
  cp "${SAMPLE_FILE}" "${CONFIG_FILE}"
  chmod 600 "${CONFIG_FILE}"
  echo "  Created ${CONFIG_FILE} — set mqtt and db passwords now."
else
  echo "[1/5] config.yaml already exists — leaving unchanged."
fi

echo "[2/5] Setting up Python virtual environment..."
if [[ ! -d "${VENV_DIR}" ]]; then
  python3 -m venv "${VENV_DIR}"
fi
"${VENV_DIR}/bin/pip" install --upgrade pip
"${VENV_DIR}/bin/pip" install -r requirements.txt

echo "[3/5] Verifying Python modules..."
"${VENV_DIR}/bin/python" -m py_compile bridge.py rollup.py

echo "[4/5] Installing systemd unit (user ${BRIDGE_USER}, ${SCRIPT_DIR})..."
sed -e "s|@BRIDGE_USER@|${BRIDGE_USER}|g" -e "s|@BRIDGE_DIR@|${SCRIPT_DIR}|g" \
  "${SERVICE_TEMPLATE}" > "${SERVICE_SRC}"
if [[ "${EUID:-$(id -u)}" -eq 0 ]]; then
  cp "${SERVICE_SRC}" "${SERVICE_DST}"
  systemctl daemon-reload
  systemctl enable "${SERVICE_NAME}"
  systemctl restart "${SERVICE_NAME}"
  echo "  Service enabled and started."
else
  echo "  Copying unit file requires root. Run:"
  echo "    sudo cp ${SERVICE_SRC} ${SERVICE_DST}"
  echo "    sudo systemctl daemon-reload"
  echo "    sudo systemctl enable --now ${SERVICE_NAME}"
fi

echo "[5/5] Status check..."
if systemctl is-active --quiet "${SERVICE_NAME}" 2>/dev/null; then
  systemctl status "${SERVICE_NAME}" --no-pager -l || true
else
  echo "  Service not running yet (configure config.yaml and run systemctl start as root)."
fi

echo
echo "=== Bridge install complete ==="
echo
echo "Logs: journalctl -u ${SERVICE_NAME} -f"
echo
