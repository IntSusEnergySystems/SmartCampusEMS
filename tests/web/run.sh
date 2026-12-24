#!/usr/bin/env bash
# B5 runner: apply migrations + fixtures, launch 6 PHP servers, run test_api.py,
# then the parity test: the import's web code (the code in production before
# the split) against this checkout in the production layout, both on
# smartcampus stubs (make_docroots.sh), compared strictly by
# tools/web_snapshot.py pair. Last, T-DEMO (test_demo.py): needs mosquitto, node
# and the Python packages of requirements.txt and server/requirements.txt.
#
# Env:
#   MYSQL_HOST (default 127.0.0.1)
#   MYSQL_PORT (default 3306)
#   MYSQL_USER (default root)
#   MYSQL_PASS (required)
#   MYSQL_DB   (default smartcampus)
#   PYTHON     for T-DEMO (default python3)
#   EMS_PARITY_REF  the commit holding the old web code (default 416ec4a, the
#                   import; needs a full clone)
#   EMS_PAIR_OUT    where `pair` keeps the bodies that differ (default: a temp
#                   dir, removed at exit; CI uploads it when the test fails)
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
mkdir -p "$TMP/stamps"     # apply.sh never creates the stamp directory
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
start_server "ems_host.demo.php" 8085

# Production layout (8083) and the old code (8084): no router, no adapter in
# the environment (the default path <site>/EMS/ems_host.php must be found).
bash "$HERE/make_docroots.sh" "$TMP/docroots" "${EMS_PARITY_REF:-416ec4a}"
start_docroot() {
  local docroot="$1"
  local port="$2"
  env -u EMS_HOST_CONFIG php -S "127.0.0.1:${port}" -t "$docroot" \
    > "$TMP/php-${port}.log" 2>&1 &
  PIDS+=("$!")
}
start_docroot "$TMP/docroots/new" 8083
start_docroot "$TMP/docroots/old" 8084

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
wait_for 8083
wait_for 8084
wait_for 8085

show_logs() {
  for log in "$TMP"/php-*.log; do
    if grep -qiE "fatal|warning|notice|deprecated" "$log"; then
      echo "---- $log" >&2
      grep -iE "fatal|warning|notice|deprecated" "$log" | head -20 >&2
    fi
  done
}

rc=0
EMS_MYSQL_CNF="$CNF" EMS_MYSQL_DB="$MYSQL_DB" python3 "$HERE/test_api.py" || rc=1

# Changed since the import (R3d: no site in the code; R5: other kinds of controls; D11: no campus name). What these files show is
# compared with the import by tests/test_web_pages.py.
REWRITTEN=(/control{b49,b52}/ /control{b49,b52}/overview.html /controlb49/script.html /monitoring/
           /assets/js/{ems-control,ems-overview,ems-script,monitoring}.js /assets/css/ems-{control,overview}.css)
echo "==> T-WEB-6: old web code (8084) vs this checkout in the production layout (8083)"
python3 "$ROOT/tools/web_snapshot.py" --urls "$HERE/urls.txt" pair http://127.0.0.1:8084 http://127.0.0.1:8083 \
  "${EMS_PAIR_OUT:-$TMP/pair}" "${REWRITTEN[@]}" || rc=1

echo "==> T-DEMO: a site from its devices to its pages (8085)"
"${PYTHON:-python3}" -W ignore "$HERE/test_demo.py" || rc=1

show_logs
exit "$rc"
