#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
# 1. every require/include of web/ targets one of these files, inside web/
got=$(grep -rhoE "(require|include)(_once)?[ (]+(__DIR__|dirname\(__DIR__\))[^;]*" web --include='*.php' \
      | grep -oE "'[^']+'" | LC_ALL=C sort -u | tr '\n' ' ')
want="'/../includes/db.php' '/../includes/ems_devices.php' '/../includes/ems_stats.php' '/db.php' '/host.php' '/includes/ems_stats.php' "
[ "$got" = "$want" ] || { echo "T-HOST: unexpected require targets: $got"; exit 1; }
# 2. no call to a smartcampus function; php -w strips comments first
for f in $(find web -name '*.php'); do
  if php -w "$f" | grep -qE "\b(sc_billing_config|sc_uliege_cost_ct|sc_dayahead_slots|sc_ocpp_[a-z_]+|ov_ocpp_[a-z0-9_]+)\s*\("; then
    echo "T-HOST: smartcampus function called in $f"; exit 1
  fi
done
echo "T-HOST OK"
