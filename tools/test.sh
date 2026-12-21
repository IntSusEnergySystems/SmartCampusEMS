#!/usr/bin/env bash
# Every check that runs on a workstation, in one command. CI runs the same
# checks plus the MySQL and PHP ones (ROADMAP.md, step B2).
#
#   tools/test.sh
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

echo "==> Python tests"
PYTHONPATH=src python3 -m unittest discover -s tests

echo "==> JavaScript syntax"
if command -v node >/dev/null; then
  for f in web/assets/js/*.js; do node --check "$f"; done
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
