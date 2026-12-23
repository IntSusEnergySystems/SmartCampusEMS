#!/usr/bin/env bash
# T-SQL-1 to T-SQL-4: verify MySQL 8.0 schema snapshot in CI.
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

echo "==> T-SQL-3: with the production stamps, only new ems-* migrations are pending"
mkdir -p "$TMP/prod_stamps"
while IFS= read -r name; do
  [ -n "$name" ] || continue
  : > "$TMP/prod_stamps/${name}.done"
done < "$HERE/production_stamps.txt"

# Those not in production_stamps.txt; add a name there once it is applied.
pending=$(cd "$HERE/migrations" && ls -- *.sql | LC_ALL=C sort \
  | grep -vxFf "$HERE/production_stamps.txt" || true)
if echo "$pending" | grep -v '^$' | grep -qv '^ems-'; then
  echo "T-SQL-3 FAIL: an imported migration would run again:" "$pending" >&2
  exit 1
fi
out=$(bash "$HERE/apply.sh" --dir "$HERE/migrations" --stamps "$TMP/prod_stamps" \
  --defaults-file "$CNF" --database "$MYSQL_DB" --dry-run) || [ $? -eq 2 ]
would=$(echo "$out" | sed -n 's/^would apply: //p')
if [ "$would" != "$pending" ] || echo "$out" | grep -qvE '^(already applied|would apply): '; then
  echo "T-SQL-3 FAIL: unexpected output:" >&2
  echo "$out" >&2
  exit 1
fi

echo "==> T-SQL-4: the pending migrations keep the rows, and can run twice"
if [ -n "$pending" ]; then
  mysql --defaults-extra-file="$CNF" -e "DROP DATABASE IF EXISTS ems_expand; CREATE DATABASE ems_expand"
  mkdir -p "$TMP/old_migrations" "$TMP/expand_stamps"
  for f in "$HERE"/migrations/*.sql; do
    if ! echo "$pending" | grep -qxF "$(basename "$f")"; then cp "$f" "$TMP/old_migrations/"; fi
  done
  bash "$HERE/apply.sh" --dir "$TMP/old_migrations" --stamps "$TMP/expand_stamps" \
    --defaults-file "$CNF" --database ems_expand > /dev/null
  rows() { mysql --defaults-extra-file="$CNF" -N ems_expand -e \
    "SELECT site, dkey, name, type, ip, description, active FROM ems_devices ORDER BY id;
     SELECT device_dkey, ckey, label, unit FROM ems_channels ORDER BY id"; }
  before=$(rows)
  for _ in 1 2; do
    for f in $pending; do mysql --defaults-extra-file="$CNF" ems_expand < "$HERE/migrations/$f"; done
  done
  [ -n "$before" ] && [ "$(rows)" = "$before" ] || { echo "T-SQL-4 FAIL: rows changed" >&2; exit 1; }
  mysql --defaults-extra-file="$CNF" -e "DROP DATABASE ems_expand"
fi

echo "T-SQL OK"
