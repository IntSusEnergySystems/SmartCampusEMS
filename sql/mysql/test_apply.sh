#!/usr/bin/env bash
# T-APPLY: unit test for sql/mysql/apply.sh using a fake mysql binary on PATH.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APPLY="${HERE}/apply.sh"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

mkdir -p "$TMP/bin" "$TMP/mig" "$TMP/stamps"
printf '[client]\nuser="u"\npassword="pw"\nhost="127.0.0.1"\n' > "$TMP/my.cnf"
chmod 600 "$TMP/my.cnf"

cat > "$TMP/bin/mysql" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
for arg in "$@"; do
  case "$arg" in
    -p*) echo "FORBIDDEN -p argument: $arg" >&2; exit 99 ;;
  esac
done
printf '%s\n' "$*" >> "$FAKE_MYSQL_LOG"
body="$(cat)"
printf '%s\n' "$body" >> "$FAKE_MYSQL_SQL"
if [ -n "${FAKE_MYSQL_FAIL_ON:-}" ] && [[ "$body" == *"$FAKE_MYSQL_FAIL_ON"* ]]; then
  echo "simulated error" >&2
  exit 1
fi
EOF
chmod +x "$TMP/bin/mysql"

export PATH="$TMP/bin:$PATH"
export FAKE_MYSQL_LOG="$TMP/mysql.args"
export FAKE_MYSQL_SQL="$TMP/mysql.sql"
: > "$FAKE_MYSQL_LOG"
: > "$FAKE_MYSQL_SQL"

printf 'SELECT 1; -- first\n' > "$TMP/mig/001_a.sql"
printf 'SELECT 2; -- second\n' > "$TMP/mig/002_b.sql"
printf 'SELECT 3; -- third\n' > "$TMP/mig/010_c.sql"
printf 'ignored\n' > "$TMP/mig/README.txt"

# 1. Dry run on empty stamps -> exit 2, would apply in order, no stamps written
set +e
out="$("$APPLY" --dir "$TMP/mig" --stamps "$TMP/stamps" --defaults-file "$TMP/my.cnf" --database testdb --dry-run)"
rc=$?
set -e
[ "$rc" -eq 2 ] || { echo "FAIL: expected exit 2 for dry-run, got $rc"; exit 1; }
expected=$'would apply: 001_a.sql\nwould apply: 002_b.sql\nwould apply: 010_c.sql'
[ "$out" = "$expected" ] || { echo "FAIL: unexpected dry-run output:\n$out"; exit 1; }
[ -z "$(ls -A "$TMP/stamps")" ] || { echo "FAIL: dry-run created stamps"; exit 1; }
[ ! -s "$FAKE_MYSQL_LOG" ] || { echo "FAIL: dry-run called mysql"; exit 1; }

# 2. Failure in the middle -> applies 001, fails on 002 (no stamp for 002 or 010), exit 1
set +e
out="$(FAKE_MYSQL_FAIL_ON="second" "$APPLY" --dir "$TMP/mig" --stamps "$TMP/stamps" --defaults-file "$TMP/my.cnf" --database testdb 2>/dev/null)"
rc=$?
set -e
[ "$rc" -eq 1 ] || { echo "FAIL: expected exit 1 on failure, got $rc"; exit 1; }
expected=$'applying: 001_a.sql\napplied: 001_a.sql\napplying: 002_b.sql'
[ "$out" = "$expected" ] || { echo "FAIL: unexpected output on mid-failure:\n$out"; exit 1; }
[ -e "$TMP/stamps/001_a.sql.done" ] || { echo "FAIL: missing stamp for 001_a.sql"; exit 1; }
[ ! -e "$TMP/stamps/002_b.sql.done" ] || { echo "FAIL: stamped failed file 002_b.sql"; exit 1; }
[ ! -e "$TMP/stamps/010_c.sql.done" ] || { echo "FAIL: stamped unreached file 010_c.sql"; exit 1; }

# 3. Re-run after fixing error -> skips 001, applies 002 and 010 in order, exit 0
out="$("$APPLY" --dir "$TMP/mig" --stamps "$TMP/stamps" --defaults-file "$TMP/my.cnf" --database testdb)"
expected=$'already applied: 001_a.sql\napplying: 002_b.sql\napplied: 002_b.sql\napplying: 010_c.sql\napplied: 010_c.sql'
[ "$out" = "$expected" ] || { echo "FAIL: unexpected re-run output:\n$out"; exit 1; }
[ -e "$TMP/stamps/002_b.sql.done" ] && [ -e "$TMP/stamps/010_c.sql.done" ] || { echo "FAIL: missing stamps"; exit 1; }

# 4. Dry run when everything is applied -> exit 0, only already applied
out="$("$APPLY" --dir "$TMP/mig" --stamps "$TMP/stamps" --defaults-file "$TMP/my.cnf" --database testdb --dry-run)"
expected=$'already applied: 001_a.sql\nalready applied: 002_b.sql\nalready applied: 010_c.sql'
[ "$out" = "$expected" ] || { echo "FAIL: unexpected clean dry-run output:\n$out"; exit 1; }

# 5. Verify mysql used --defaults-extra-file and never -p
grep -q -- "--defaults-extra-file=$TMP/my.cnf testdb" "$FAKE_MYSQL_LOG" || { echo "FAIL: missing --defaults-extra-file"; exit 1; }
if grep -qE '(^| )-p' "$FAKE_MYSQL_LOG"; then
  echo "FAIL: found -p flag in mysql args"
  exit 1
fi

echo "T-APPLY OK"
