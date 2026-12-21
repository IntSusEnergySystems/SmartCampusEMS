-- ============================================================
-- Smart Campus EMS — migration 008: pre-aggregated rollup tables
-- ------------------------------------------------------------
-- Purpose: keep raw 1-minute ems_readings as the untouched source of
-- truth (kept forever — see docs/monitoring_data_strategy.md), while
-- adding three aggregate tiers so /api/monitoring.php?action=series
-- reads a tiny pre-bucketed table for medium/long ranges (week / month
-- / all) instead of scanning + bucketing the full raw history on every
-- request. Long-range charts become constant-time regardless of history.
--
-- Tiers (bucket start is UTC, epoch-aligned):
--   ems_readings_15m  — every 15 min (900 s)   → short/medium ranges
--   ems_readings_1h   — every hour   (3600 s)  → month range
--   ems_readings_1d   — every day    (86400 s) → "all" / multi-month
-- Columns: avg_v / min_v / max_v / cnt  (cnt = raw samples aggregated).
--
-- Filled by EMS/server/rollup.py:
--   --backfill    once, over all existing raw history
--   --incremental every 15 min via cron (re-aggregates the last ~2 h,
--                idempotent via ON DUPLICATE KEY UPDATE so open buckets
--                are rewritten as new raw rows arrive)
--
-- JSON shape of the monitoring API is unchanged; rollups are a read
-- optimisation. If a tier is empty (e.g. mid-migration, before the
-- initial backfill), the API transparently falls back to raw.
--
-- Apply: mysql -u smartcampus -p smartcampus < sql/migrations/008_ems_rollups.sql
-- Idempotent (CREATE TABLE IF NOT EXISTS).
-- ============================================================

SET NAMES utf8mb4;

-- 15-minute aggregates
CREATE TABLE IF NOT EXISTS ems_readings_15m (
  ts_bucket DATETIME     NOT NULL,           -- bucket start (UTC), 15-min aligned
  site      VARCHAR(8)   NOT NULL,
  device    VARCHAR(40)  NOT NULL,
  channel   VARCHAR(40)  NOT NULL,
  avg_value DOUBLE       DEFAULT NULL,
  min_value DOUBLE       DEFAULT NULL,
  max_value DOUBLE       DEFAULT NULL,
  cnt       INT          NOT NULL DEFAULT 0,
  PRIMARY KEY (ts_bucket, device, channel),
  INDEX idx_dev_chan_bucket (device, channel, ts_bucket),
  INDEX idx_site_bucket (site, ts_bucket)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 1-hour aggregates
CREATE TABLE IF NOT EXISTS ems_readings_1h (
  ts_bucket DATETIME     NOT NULL,
  site      VARCHAR(8)   NOT NULL,
  device    VARCHAR(40)  NOT NULL,
  channel   VARCHAR(40)  NOT NULL,
  avg_value DOUBLE       DEFAULT NULL,
  min_value DOUBLE       DEFAULT NULL,
  max_value DOUBLE       DEFAULT NULL,
  cnt       INT          NOT NULL DEFAULT 0,
  PRIMARY KEY (ts_bucket, device, channel),
  INDEX idx_dev_chan_bucket (device, channel, ts_bucket),
  INDEX idx_site_bucket (site, ts_bucket)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 1-day aggregates
CREATE TABLE IF NOT EXISTS ems_readings_1d (
  ts_bucket DATETIME     NOT NULL,
  site      VARCHAR(8)   NOT NULL,
  device    VARCHAR(40)  NOT NULL,
  channel   VARCHAR(40)  NOT NULL,
  avg_value DOUBLE       DEFAULT NULL,
  min_value DOUBLE       DEFAULT NULL,
  max_value DOUBLE       DEFAULT NULL,
  cnt       INT          NOT NULL DEFAULT 0,
  PRIMARY KEY (ts_bucket, device, channel),
  INDEX idx_dev_chan_bucket (device, channel, ts_bucket),
  INDEX idx_site_bucket (site, ts_bucket)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
