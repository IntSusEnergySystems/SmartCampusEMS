#!/usr/bin/env bash
# install_mosquitto.sh — Smart Campus EMS MQTT broker (TLS :8883, password auth)
#
# RUN AS ROOT on the server, from this directory:
#   sudo BROKER_HOST=<name of the server> bash install_mosquitto.sh
#
#   BROKER_HOST  (required) the name the clients connect to; in the certificate
#   CERT_DIR     (default: /etc/letsencrypt/live/$BROKER_HOST) fullchain.pem, privkey.pem
#
# Credentials: set env vars before running, or leave unset to auto-generate and print.
#   MQTT_PI_USER      (default: smartcampus_pi)
#   MQTT_PI_PASSWORD  (default: random)
#   MQTT_BRIDGE_USER  (default: smartcampus_bridge)
#   MQTT_BRIDGE_PASSWORD (default: random)
#
# Idempotent: backs up existing mosquitto config before changes.

set -euo pipefail

BROKER_HOST="${BROKER_HOST:-}"
if [[ -z "${BROKER_HOST}" ]]; then
  echo "ERROR: BROKER_HOST is not set (the name of this server in its certificate)" >&2
  exit 1
fi
CERT_DIR="${CERT_DIR:-/etc/letsencrypt/live/${BROKER_HOST}}"

if [[ "${EUID:-$(id -u)}" -ne 0 ]]; then
  echo "ERROR: run this script as root (sudo bash $0)" >&2
  exit 1
fi

FULLCHAIN="${CERT_DIR}/fullchain.pem"
PRIVKEY="${CERT_DIR}/privkey.pem"
CONF_D="/etc/mosquitto/conf.d"
EMS_CONF="${CONF_D}/smartcampus-ems.conf"
PASSWD_FILE="/etc/mosquitto/smartcampus_passwd"
CREDS_FILE="/etc/mosquitto/smartcampus_ems_credentials.txt"

MQTT_PI_USER="${MQTT_PI_USER:-smartcampus_pi}"
MQTT_BRIDGE_USER="${MQTT_BRIDGE_USER:-smartcampus_bridge}"

gen_password() {
  openssl rand -base64 24 | tr -d '/+=' | head -c 24
}

MQTT_PI_PASSWORD="${MQTT_PI_PASSWORD:-$(gen_password)}"
MQTT_BRIDGE_PASSWORD="${MQTT_BRIDGE_PASSWORD:-$(gen_password)}"

echo "=== Smart Campus EMS — Mosquitto install ==="
echo

if [[ ! -f "${FULLCHAIN}" || ! -f "${PRIVKEY}" ]]; then
  echo "ERROR: Let's Encrypt certificate not found at ${CERT_DIR}" >&2
  echo "Expected: ${FULLCHAIN} and ${PRIVKEY}" >&2
  exit 1
fi

echo "[1/6] Installing mosquitto packages..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y mosquitto mosquitto-clients openssl

echo "[2/6] Backing up existing mosquitto configuration..."
STAMP="$(date +%Y%m%d_%H%M%S)"
if [[ -f /etc/mosquitto/mosquitto.conf ]]; then
  cp -a /etc/mosquitto/mosquitto.conf "/etc/mosquitto/mosquitto.conf.bak.${STAMP}"
fi
if [[ -f "${EMS_CONF}" ]]; then
  cp -a "${EMS_CONF}" "${EMS_CONF}.bak.${STAMP}"
fi
if [[ -f "${PASSWD_FILE}" ]]; then
  cp -a "${PASSWD_FILE}" "${PASSWD_FILE}.bak.${STAMP}"
fi

echo "[3/6] Writing TLS listener on port 8883 (all interfaces)..."
mkdir -p "${CONF_D}"
cat > "${EMS_CONF}" <<EOF
# Smart Campus EMS — added by install_mosquitto.sh (${STAMP})
# Broker FQDN: ${BROKER_HOST}
# Pi connects remotely on :8883; bridge connects via 127.0.0.1:8883

per_listener_settings true

listener 8883 0.0.0.0
protocol mqtt

certfile ${FULLCHAIN}
keyfile ${PRIVKEY}

allow_anonymous false
password_file ${PASSWD_FILE}

# TLS 1.2+ (mosquitto 2.x defaults are acceptable for internal IoT use)
EOF

# Ensure main config includes conf.d (Debian package usually does)
if ! grep -q '^include_dir' /etc/mosquitto/mosquitto.conf 2>/dev/null; then
  echo "include_dir ${CONF_D}" >> /etc/mosquitto/mosquitto.conf
fi

echo "[4/6] Configuring password authentication..."
touch "${PASSWD_FILE}"
chmod 640 "${PASSWD_FILE}"
chown root:mosquitto "${PASSWD_FILE}"

# Create or update users (mosquitto_passwd -b overwrites that user)
mosquitto_passwd -b "${PASSWD_FILE}" "${MQTT_PI_USER}" "${MQTT_PI_PASSWORD}"
mosquitto_passwd -b "${PASSWD_FILE}" "${MQTT_BRIDGE_USER}" "${MQTT_BRIDGE_PASSWORD}"

echo "[5/6] Enabling and starting mosquitto..."
systemctl enable mosquitto
systemctl restart mosquitto
sleep 1
if ! systemctl is-active --quiet mosquitto; then
  echo "ERROR: mosquitto failed to start. Check: journalctl -u mosquitto -n 50" >&2
  exit 1
fi

echo "[6/6] Opening firewall port 8883 (if ufw/iptables present)..."
if command -v ufw >/dev/null 2>&1 && ufw status | grep -qi active; then
  ufw allow 8883/tcp comment 'Smart Campus EMS MQTT TLS' || true
  echo "  ufw: allowed 8883/tcp"
elif command -v iptables >/dev/null 2>&1; then
  if ! iptables -C INPUT -p tcp --dport 8883 -j ACCEPT 2>/dev/null; then
    iptables -I INPUT -p tcp --dport 8883 -j ACCEPT || true
    echo "  iptables: added rule for 8883/tcp (not persisted — add to your firewall script if needed)"
  fi
else
  echo "  No active ufw/iptables detected — ensure port 8883 is reachable externally."
fi

# Save credentials for operator (root-readable)
cat > "${CREDS_FILE}" <<EOF
# Smart Campus EMS MQTT credentials — $(date -Iseconds)
# Broker: ${BROKER_HOST}:8883 (TLS)
# Copy passwords into EMS/server/config.yaml (bridge) and Pi-side EMS config.
#
PI_USER=${MQTT_PI_USER}
PI_PASSWORD=${MQTT_PI_PASSWORD}
BRIDGE_USER=${MQTT_BRIDGE_USER}
BRIDGE_PASSWORD=${MQTT_BRIDGE_PASSWORD}
EOF
chmod 600 "${CREDS_FILE}"

echo
echo "=== Mosquitto installed successfully ==="
echo
echo "Listener: 0.0.0.0:8883 (TLS, password required, no anonymous access)"
echo "Certificate: ${FULLCHAIN}"
echo "Password file: ${PASSWD_FILE}"
echo "Credentials saved to: ${CREDS_FILE}  (root only, chmod 600)"
echo
echo "NEXT STEPS (non-root unless noted):"
echo "  1. Copy bridge password into EMS/server/config.yaml (mqtt.username/password)."
echo "  2. Configure the Pi EMS with PI_USER/PI_PASSWORD and broker ${BROKER_HOST}:8883."
echo "  3. Apply DB migration: mysql -u smartcampus -p smartcampus < sql/migrations/003_ems.sql"
echo "  4. Run install_bridge.sh as user smartcampus."
echo
echo "Quick local test (bridge user, TLS):"
echo "  mosquitto_sub -h 127.0.0.1 -p 8883 --cafile /etc/ssl/certs/ca-certificates.crt \\"
echo "    -u '${MQTT_BRIDGE_USER}' -P '<see ${CREDS_FILE}>' -t 'smartcampus/#' -v"
echo
