#!/usr/bin/env bash
# T-SQL-1, T-SQL-2, T-SQL-3: verify MySQL 8.0 schema snapshot in CI.
#
# Env:
#   MYSQL_HOST (default 127.0.0.1)
#   MYSQL_PORT (default 3306)
#   MYSQL_USER (default root)
#   MYSQL_PASS (required)
#   MYSQL_DB   (default smartcampus)
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MYSQL_HOST="${MYSQL_HOST:-127.0.0.1}"
MYSQL_PORT="${MYSQL_PORT:-3306}"
MYSQL_USER="${MYSQL_USER:-root}"
MYSQL_PASS="${MYSQL_PASS:?MYSQL_PASS is required}"
MYSQL_DB="${MYSQL_DB:-smartcampus}"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

umask 077
CNF="$TMP/my.cnf"
cat > "$CNF" <<EOF
[client]
host="${MYSQL_HOST}"
port=${MYSQL_PORT}
user="${MYSQL_USER}"
password="${MYSQL_PASS}"
EOF

echo "==> T-APPLY"
bash "$HERE/test_apply.sh"

echo "==> T-SQL-1: apply migrations and diff normalized schema snapshot"
mkdir -p "$TMP/stamps"
bash "$HERE/apply.sh" --dir "$HERE/migrations" --stamps "$TMP/stamps" \
  --defaults-file "$CNF" --database "$MYSQL_DB"

TABLES=$(mysql --defaults-extra-file="$CNF" -N -e "SHOW TABLES LIKE 'ems\_%'" "$MYSQL_DB")
mysqldump --defaults-extra-file="$CNF" --no-data --skip-comments --skip-dump-date \
  --triggers --no-tablespaces "$MYSQL_DB" $TABLES > "$TMP/dump.sql"
python3 "$HERE/normalize.py" "$TMP/dump.sql" > "$TMP/actual.sql"

if ! diff -u "$HERE/schema.snapshot.sql" "$TMP/actual.sql"; then
  echo "T-SQL-1 FAIL: schema mismatch against schema.snapshot.sql" >&2
  exit 1
fi

echo "==> T-SQL-2: re-run apply.sh applies nothing"
out=$(bash "$HERE/apply.sh" --dir "$HERE/migrations" --stamps "$TMP/stamps" \
  --defaults-file "$CNF" --database "$MYSQL_DB")
if echo "$out" | grep -vq '^already applied: '; then
  echo "T-SQL-2 FAIL: unexpected output:" >&2
  echo "$out" >&2
  exit 1
fi

echo "==> T-SQL-3: dry-run with production stamps applies nothing"
mkdir -p "$TMP/prod_stamps"
while IFS= read -r name; do
  [ -n "$name" ] || continue
  : > "$TMP/prod_stamps/${name}.done"
done < "$HERE/production_stamps.txt"

out=$(bash "$HERE/apply.sh" --dir "$HERE/migrations" --stamps "$TMP/prod_stamps" \
  --defaults-file "$CNF" --database "$MYSQL_DB" --dry-run)
if echo "$out" | grep -vq '^already applied: '; then
  echo "T-SQL-3 FAIL: unexpected output:" >&2
  echo "$out" >&2
  exit 1
fi

echo "T-SQL OK"
