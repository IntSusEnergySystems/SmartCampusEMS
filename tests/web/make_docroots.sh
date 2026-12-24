#!/usr/bin/env bash
# Build two docroots for the CI parity test (run.sh), both on smartcampus stubs:
#   <out>/old  the web code at <ref> (the import: smartcampus's layout before the
#              split, its pages calling smartcampus functions directly)
#   <out>/new  this checkout in the production layout after the split: the core
#              as a real directory in EMS/core (as the submodule is), the
#              smartcampus symlinks, examples/host/ems_host.smartcampus.php as
#              EMS/ems_host.php, found by its default path (no EMS_HOST_CONFIG)
#
# Usage: tests/web/make_docroots.sh <out dir> [<ref>]   (default ref: 416ec4a)
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
OUT="${1:?usage: $0 <out dir> [<ref>]}"
REF="${2:-416ec4a}"
STUB="$HERE/sc_stub"

if ! git -C "$ROOT" cat-file -e "${REF}^{commit}" 2>/dev/null; then
  echo "make_docroots: commit ${REF} not found (a shallow clone? check out with fetch-depth: 0)" >&2
  exit 1
fi
[ ! -e "$OUT/old" ] && [ ! -e "$OUT/new" ] || { echo "make_docroots: $OUT/old or $OUT/new exists" >&2; exit 1; }

site_stubs() {   # the smartcampus files the EMS pages use, stubbed
  local site="$1"
  mkdir -p "$site/includes" "$site/EMS"
  cp "$HERE/sc_like_db.php" "$site/includes/db.php"
  cp "$STUB/billing.php" "$STUB/charge_live.php" "$STUB/ocpp_monitoring.php" "$STUB/ocpp_presence.php" "$site/includes/"
  cp -a "$ROOT/tests/fixtures/sites/campus/config" "$site/EMS/config"
}

# --- old: the import, laid out as smartcampus was before the split -----------
OLD="$OUT/old"
mkdir -p "$OLD"
git -C "$ROOT" archive "$REF" web | tar -x -C "$OUT" --transform 's#^web#old#'
site_stubs "$OLD"
ln -s control "$OLD/controlb49"
ln -s control "$OLD/controlb52"

# --- new: this checkout, laid out as smartcampus is after the split ----------
NEW="$OUT/new"
mkdir -p "$NEW/EMS/core" "$NEW/api" "$NEW/bin" "$NEW/assets/js" "$NEW/assets/css"
site_stubs "$NEW"
cp -a "$ROOT/web" "$NEW/EMS/core/web"
cp "$ROOT/examples/host/ems_host.smartcampus.php" "$NEW/EMS/ems_host.php"
cp "$STUB/ems_host_ocpp.php" "$NEW/EMS/ems_host_ocpp.php"
ln -s EMS/core/web/control "$NEW/control"
ln -s control "$NEW/controlb49"
ln -s control "$NEW/controlb52"
ln -s EMS/core/web/monitoring "$NEW/monitoring"
ln -s ../EMS/core/web/api/monitoring.php "$NEW/api/monitoring.php"
ln -s ../EMS/core/web/bin/ems_stats.php "$NEW/bin/ems_stats.php"
for f in ems_devices.php ems_stats.php; do
  ln -s "../EMS/core/web/includes/$f" "$NEW/includes/$f"
done
for d in js css; do
  for f in "$ROOT/web/assets/$d"/*; do
    ln -s "../../EMS/core/web/assets/$d/$(basename "$f")" "$NEW/assets/$d/$(basename "$f")"
  done
done

# every symlink must resolve
broken=$(find "$NEW" "$OLD" -xtype l)
[ -z "$broken" ] || { echo "make_docroots: broken symlinks: $broken" >&2; exit 1; }
echo "make_docroots: $OLD ($REF) and $NEW ready"
