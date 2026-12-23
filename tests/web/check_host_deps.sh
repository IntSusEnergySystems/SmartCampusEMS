#!/usr/bin/env bash
# T-HOST: the EMS pages reach the host only through web/includes/host.php.
#   1. every require/include in web/ is one of ALLOWED below (file: statement)
#   2. the only sc_* functions called are the four of web/includes/db.php
#   3. no smartcampus name: SC_* constants, ov_ocpp_* helpers
# Comments are stripped with `php -w` first, so PHP is required.
set -euo pipefail
cd "$(dirname "$0")/../.."
command -v php >/dev/null || { echo "T-HOST: php not found" >&2; exit 1; }

ALLOWED="web/api/monitoring.php: require_once __DIR__ . '/../includes/db.php';
web/api/monitoring.php: require_once __DIR__ . '/../includes/ems_stats.php';
web/api/monitoring.php: require_once __DIR__ . '/../includes/ems_web.php';
web/bin/ems_stats.php: require_once dirname(__DIR__) . '/includes/ems_stats.php';
web/control/api.php: require_once __DIR__ . '/../includes/ems_devices.php';
web/control/overview-api.php: require_once __DIR__ . '/../includes/ems_devices.php';
web/control/script-api.php: require_once __DIR__ . '/../includes/ems_devices.php';
web/includes/db.php: require_once __DIR__ . '/host.php';
web/includes/ems_devices.php: require_once __DIR__ . '/db.php';
web/includes/ems_devices.php: require_once __DIR__ . '/ems_web.php';
web/includes/ems_stats.php: require_once __DIR__ . '/ems_web.php';
web/includes/ems_web.php: require_once __DIR__ . '/db.php';
web/includes/ems_web.php: require_once __DIR__ . '/ems_yaml.php';
web/includes/host.php: require \$file;"

mapfile -t files < <(find web -name '*.php' | LC_ALL=C sort)
[ "${#files[@]}" -gt 0 ] || { echo "T-HOST: no PHP file under web/"; exit 1; }

fail=0
got=""
for f in "${files[@]}"; do
  src="$(php -w "$f")"          # a file php cannot read stops the test (set -e)
  while IFS= read -r stmt; do
    [ -z "$stmt" ] || got+="${f}: $(printf '%s' "$stmt" | tr -s ' ')"$'\n'
  done < <(printf '%s' "$src" | grep -oE "\b(require|include)(_once)?\b[^;]*;" || true)

  bad="$(printf '%s' "$src" | grep -oE "\bsc_[a-z0-9_]+\s*\(" | sed -E 's/\s*\($//' \
         | grep -vxE "sc_(config|realtime|db|json)" | LC_ALL=C sort -u | tr '\n' ' ' || true)"
  [ -z "$bad" ] || { echo "T-HOST: ${f} calls smartcampus function(s): ${bad}"; fail=1; }

  bad="$(printf '%s' "$src" | grep -oE "\bSC_[A-Z0-9_]+\b|\bov_ocpp_[a-z0-9_]+\b" | LC_ALL=C sort -u | tr '\n' ' ' || true)"
  [ -z "$bad" ] || { echo "T-HOST: ${f} uses smartcampus name(s): ${bad}"; fail=1; }
done

got="$(printf '%s' "$got" | LC_ALL=C sort)"
want="$(printf '%s\n' "$ALLOWED" | LC_ALL=C sort)"
if [ "$got" != "$want" ]; then
  echo "T-HOST: require/include statements differ from the allowed list:"
  diff <(printf '%s\n' "$want") <(printf '%s\n' "$got") | sed 's/^/  /' || true
  fail=1
fi

[ "$fail" -eq 0 ] || exit 1
echo "T-HOST OK (${#files[@]} files)"
