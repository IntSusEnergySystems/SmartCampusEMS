#!/usr/bin/env python3
"""Smart Campus EMS — raw → rollup aggregator.

Maintains three pre-aggregated tiers derived from `ems_readings`:
  ems_readings_15m  (900 s)    ems_readings_1h (3600 s)    ems_readings_1d (86400 s)
Each tier row holds avg/min/max/cnt over the raw 1-minute samples in that bucket.

The website reads these tiers for medium/long ranges so charts stay fast and
constant-time as the raw table grows (see docs/monitoring_data_strategy.md).
Raw `ems_readings` is never modified or purged by this tool.

Usage (run from the same directory as config.yaml, i.e. the bridge's manual
checkout at /home/sylvain/scripts/smartcampus-ems):

  rollup.py --backfill              # one-time, over all existing raw history
  rollup.py --incremental           # cron: re-aggregate the last ~2 h (idempotent)
  rollup.py --incremental --window-hours 6

The incremental run re-aggregates a trailing window so the currently-open
bucket of each tier is rewritten as new raw rows arrive. Inserts use
ON DUPLICATE KEY UPDATE, so re-running over the same window is safe.
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pymysql
import yaml

LOG = logging.getLogger("smartcampus-ems-rollup")

CONFIG_PATH = Path(__file__).resolve().parent / "config.yaml"

# bucket seconds per tier (must match sql/migrations/008_ems_rollups.sql)
TIERS: list[tuple[str, int]] = [
    ("ems_readings_15m", 900),
    ("ems_readings_1h", 3600),
    ("ems_readings_1d", 86400),
]


def load_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"Missing config file: {path} (copy config.sample.yaml)")
    with path.open(encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh)
    if not isinstance(cfg, dict):
        raise ValueError("Config root must be a mapping")
    return cfg


def connect(cfg: dict[str, Any]) -> pymysql.connections.Connection:
    db = cfg["db"]
    return pymysql.connect(
        host=db["host"], user=db["user"], password=db["pass"], database=db["name"],
        charset="utf8mb4", autocommit=True,
    )


def aggregate_window(
    conn: pymysql.connections.Connection,
    table: str,
    bucket_sec: int,
    from_dt: datetime,
    to_dt: datetime,
) -> int:
    """Aggregate raw rows in [from_dt, to_dt) into one tier; return rows inserted."""
    bucket_sql = f"FROM_UNIXTIME(FLOOR(UNIX_TIMESTAMP(ts)/{int(bucket_sec)})*{int(bucket_sec)})"
    sql = f"""
        INSERT INTO {table} (ts_bucket, site, device, channel, avg_value, min_value, max_value, cnt)
        SELECT {bucket_sql} AS tb, site, device, channel,
               AVG(value), MIN(value), MAX(value), COUNT(*)
          FROM ems_readings
         WHERE ts >= %s AND ts < %s AND value IS NOT NULL
         GROUP BY tb, site, device, channel
        ON DUPLICATE KEY UPDATE
          avg_value = VALUES(avg_value),
          min_value = VALUES(min_value),
          max_value = VALUES(max_value),
          cnt       = VALUES(cnt)
    """
    with conn.cursor() as cur:
        cur.execute(sql, (from_dt, to_dt))
        return cur.rowcount


def round_bucket(dt: datetime, bucket_sec: int) -> datetime:
    """Snap a naive UTC datetime down to the tier bucket boundary."""
    secs = int(dt.replace(tzinfo=timezone.utc).timestamp())
    secs -= secs % bucket_sec
    return datetime.fromtimestamp(secs, tz=timezone.utc).replace(tzinfo=None)


def run_incremental(conn: pymysql.connections.Connection, window_hours: int) -> None:
    """Re-aggregate the trailing window for every tier (idempotent).

    The window END is the real current time so the currently-open bucket of
    each tier is re-aggregated on every run (no lag). The window START is
    snapped DOWN to the tier boundary to fully cover the boundary bucket.
    """
    now = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    window_start = now - timedelta(hours=window_hours)
    for table, sec in TIERS:
        start = round_bucket(window_start, sec)
        n = aggregate_window(conn, table, sec, start, now)
        LOG.info("%s: aggregated %d buckets from %s to %s", table, n, start, now)


def run_backfill(conn: pymysql.connections.Connection, chunk_days: int = 1) -> None:
    """Aggregate all existing raw history into every tier, chunked by day."""
    with conn.cursor() as cur:
        cur.execute("SELECT MIN(ts), MAX(ts) FROM ems_readings")
        lo, hi = cur.fetchone()
    if lo is None or hi is None:
        LOG.warning("ems_readings is empty — nothing to backfill")
        return

    total_tables = len(TIERS)
    cursor = lo
    spans: list[tuple[datetime, datetime]] = []
    while cursor < hi:
        nxt = min(cursor + timedelta(days=chunk_days), hi)
        spans.append((cursor, nxt))
        cursor = nxt
    LOG.info("Backfilling %d chunks of %d day(s) across %d tiers over [%s, %s)",
             len(spans), chunk_days, total_tables, lo, hi)

    for table, sec in TIERS:
        t0 = time.time()
        written = 0
        for frm, to in spans:
            written += aggregate_window(conn, table, sec, frm, to)
        LOG.info("%s: wrote/updated %d rows in %.1fs", table, written, time.time() - t0)


def main() -> int:
    ap = argparse.ArgumentParser(description="Smart Campus EMS rollup aggregator")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--backfill", action="store_true",
                   help="one-time: aggregate all existing raw history into every tier")
    g.add_argument("--incremental", action="store_true",
                   help="cron: re-aggregate the last --window-hours into every tier")
    ap.add_argument("--window-hours", type=int, default=2,
                    help="trailing window for --incremental (default 2; covers the open bucket)")
    ap.add_argument("--config", type=Path, default=CONFIG_PATH, help="path to config.yaml")
    ap.add_argument("--chunk-days", type=int, default=1,
                    help="backfill chunk size in days (default 1)")
    args = ap.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )

    cfg = load_config(args.config)
    conn = connect(cfg)
    try:
        if args.backfill:
            run_backfill(conn, chunk_days=args.chunk_days)
        else:
            run_incremental(conn, window_hours=args.window_hours)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
