#!/usr/bin/env bash
# Assemble the edge collector tree from core + site EMS directories.
#
# Usage:
#   deploy/assemble.sh <core dir> <site EMS dir> <out dir>
#
# Builds <out dir>/EMS/ containing:
#   src/, scripts/, deploy/, requirements.txt   from <core dir>
#   config/                                     from <site EMS dir>/config/
#   scripts/ (added to the core's)              from <site EMS dir>/scripts/, if any
#   pages/  (if the site has its own pages)     from <site EMS dir>/pages/
# Refuses to run if <out dir> already exists and is non-empty.
set -euo pipefail

if [ $# -ne 3 ]; then
  echo "usage: $0 <core dir> <site EMS dir> <out dir>" >&2
  exit 1
fi

CORE_DIR="$1"
SITE_EMS_DIR="$2"
OUT_DIR="$3"

[ -d "$CORE_DIR/src" ] || { echo "ERROR: missing $CORE_DIR/src" >&2; exit 1; }
[ -d "$CORE_DIR/scripts" ] || { echo "ERROR: missing $CORE_DIR/scripts" >&2; exit 1; }
[ -d "$CORE_DIR/deploy" ] || { echo "ERROR: missing $CORE_DIR/deploy" >&2; exit 1; }
[ -f "$CORE_DIR/requirements.txt" ] || { echo "ERROR: missing $CORE_DIR/requirements.txt" >&2; exit 1; }
[ -d "$SITE_EMS_DIR/config" ] || { echo "ERROR: missing $SITE_EMS_DIR/config" >&2; exit 1; }

if [ -e "$OUT_DIR" ]; then
  if [ ! -d "$OUT_DIR" ]; then
    echo "ERROR: $OUT_DIR exists and is not a directory" >&2
    exit 1
  fi
  if [ -n "$(ls -A "$OUT_DIR")" ]; then
    echo "ERROR: $OUT_DIR already exists and is not empty" >&2
    exit 1
  fi
fi

DST="${OUT_DIR}/EMS"
mkdir -p "$DST"

rsync -a --exclude='__pycache__/' --exclude='*.pyc' --exclude='*.egg-info/' "$CORE_DIR/src/" "$DST/src/"
rsync -a --exclude='__pycache__/' --exclude='*.pyc' "$CORE_DIR/scripts/" "$DST/scripts/"
rsync -a --exclude='__pycache__/' --exclude='*.pyc' "$CORE_DIR/deploy/" "$DST/deploy/"
cp -p "$CORE_DIR/requirements.txt" "$DST/requirements.txt"
rsync -a --exclude='__pycache__/' --exclude='*.pyc' "$SITE_EMS_DIR/config/" "$DST/config/"
if [ -d "$SITE_EMS_DIR/scripts" ]; then
  rsync -a --exclude='__pycache__/' --exclude='*.pyc' "$SITE_EMS_DIR/scripts/" "$DST/scripts/"
fi
if [ -d "$SITE_EMS_DIR/pages" ]; then
  rsync -a "$SITE_EMS_DIR/pages/" "$DST/pages/"
fi
