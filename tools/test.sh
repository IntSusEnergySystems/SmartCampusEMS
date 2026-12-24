#!/usr/bin/env bash
# Every check that runs on a workstation, in one command. CI runs the same
# checks plus the MySQL and PHP ones.
#
#   tools/test.sh
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

echo "==> Python tests"
PYTHONPATH=src python3 -m unittest discover -s tests

echo "==> Size of the functions"
python3 tools/check_sizes.py

echo "==> JavaScript syntax"
if command -v node >/dev/null; then
  for f in web/assets/js/*.js src/smartcampus_ems/static/*.js; do node --check "$f"; done
  # The script written inside each page of a local site.
  for f in src/smartcampus_ems/static/*.html; do
    sed -n '/<script>$/,/^<\/script>/p' "$f" | sed '1d;$d' | node --check -
  done
  echo "ok"
else
  echo "skipped (node not installed)"
fi

echo "==> PHP syntax"
if command -v php >/dev/null; then
  find web -name '*.php' -print0 | xargs -0 -n1 php -l >/dev/null
  echo "ok"
else
  echo "skipped (php not installed; CI runs it)"
fi

echo "==> Public-repository scan"
python3 tools/check_public.py --strict

echo "==> all local checks passed"
