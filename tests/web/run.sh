#!/usr/bin/env bash
# B5 runner: apply migrations + fixtures, launch 3 PHP servers, run test_api.py.
#
# Env:
#   MYSQL_HOST (default 127.0.0.1)
#   MYSQL_PORT (default 3306)
#   MYSQL_USER (default root)
#   MYSQL_PASS (required)
#   MYSQL_DB   (default smartcampus)
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"

MYSQL_HOST="${MYSQL_HOST:-127.0.0.1}"
MYSQL_PORT="${MYSQL_PORT:-3306}"
MYSQL_USER="${MYSQL_USER:-root}"
MYSQL_PASS="${MYSQL_PASS:?MYSQL_PASS is required}"
MYSQL_DB="${MYSQL_DB:-smartcampus}"

TMP="$(mktemp -d)"
PIDS=()
cleanup() {
  for pid in "${PIDS[@]:-}"; do
    kill "$pid" 2>/dev/null || true
  done
  rm -rf "$TMP"
}
trap cleanup EXIT

umask 077
CNF="$TMP/my.cnf"
cat > "$CNF" <<EOF
[client]
host="${MYSQL_HOST}"
port=${MYSQL_PORT}
user="${MYSQL_USER}"
password="${MYSQL_PASS}"
EOF

# Reset database for a clean deterministic fixture load.
mysql --defaults-extra-file="$CNF" -e "DROP DATABASE IF EXISTS \`${MYSQL_DB}\`; CREATE DATABASE \`${MYSQL_DB}\` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;"
bash "$ROOT/sql/mysql/apply.sh" --dir "$ROOT/sql/mysql/migrations" --stamps "$TMP/stamps" \
  --defaults-file "$CNF" --database "$MYSQL_DB"
mysql --defaults-extra-file="$CNF" "$MYSQL_DB" < "$HERE/fixtures.sql"

export EMS_DB_HOST="$MYSQL_HOST"
export EMS_DB_NAME="$MYSQL_DB"
export EMS_DB_USER="$MYSQL_USER"
export EMS_DB_PASS="$MYSQL_PASS"

start_server() {
  local adapter="$1"
  local port="$2"
  EMS_HOST_CONFIG="$HERE/$adapter" \
    php -S "127.0.0.1:${port}" -t "$ROOT/web" "$HERE/router.php" \
    > "$TMP/php-${port}.log" 2>&1 &
  PIDS+=("$!")
}

start_server "ems_host.test.php" 8080
start_server "ems_host.nohooks.php" 8081
start_server "ems_host.sc_like.php" 8082

wait_for() {
  local port="$1"
  for _ in $(seq 1 50); do
    if python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:${port}/controlb49/api.php?action=devices', timeout=2).read()" >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.1
  done
  echo "Server on port ${port} did not start:" >&2
  cat "$TMP/php-${port}.log" >&2 || true
  exit 1
}

wait_for 8080
wait_for 8081
wait_for 8082

EMS_MYSQL_CNF="$CNF" EMS_MYSQL_DB="$MYSQL_DB" python3 "$HERE/test_api.py"
