#!/usr/bin/env bash
# List the smartcampus commits that this repository has not taken over yet.
#
# Until the cut-over (ROADMAP.md, Phase C) the EMS still runs from the private
# smartcampus repository, and people may still fix it there. Every such commit
# must be ported here, or explicitly marked as site-only. This script lists the
# commits after the last synced one that touch an imported file or folder.
#
# Usage:
#   tools/check_upstream.sh [path-to-smartcampus]          # one line per commit
#   tools/check_upstream.sh [path-to-smartcampus] --files  # with changed files
#
# After porting (or classifying) every listed commit, set `synced=` in
# tools/UPSTREAM to the newest listed commit id. At the cut-over the list
# must be empty.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SC="${1:-$HOME/svn/smartcampus}"
MODE="${2:-}"

SYNCED="$(awk -F= '/^synced=/{print $2}' "${ROOT}/tools/UPSTREAM")"
if [[ -z "${SYNCED}" ]]; then
  echo "ERROR: no synced= line in tools/UPSTREAM" >&2
  exit 1
fi

git -C "${SC}" fetch -q origin 2>/dev/null || echo "warning: git fetch failed; using local refs" >&2

# Every imported source file, plus the folders where new EMS files could appear.
mapfile -t PATHS < <(grep -v '^#' "${ROOT}/tools/import_manifest.tsv" | cut -f2)
PATHS+=(EMS/src EMS/tests EMS/config EMS/server EMS/scripts EMS/deploy
        control api/monitoring.php includes/ems_devices.php includes/ems_stats.php
        bin/ems_stats.php assets/js assets/css monitoring sql/migrations
        docs/ems_strategy.md docs/ems_control.md docs/ems_overview.md docs/realtime.md
        docs/monitoring_data_strategy.md docs/ems_battery_stats.md docs/EEM_MA371_modbus.md)

ARGS=(--format='%h %ad %an  %s' --date=short)
if [[ "${MODE}" == "--files" ]]; then
  ARGS+=(--name-status)
fi

OUT="$(git -C "${SC}" log "${ARGS[@]}" "${SYNCED}..origin/main" -- "${PATHS[@]}")"
if [[ -z "${OUT}" ]]; then
  echo "up to date: no smartcampus commit after ${SYNCED:0:7} touches the EMS"
else
  echo "${OUT}"
  exit 3
fi
