-- ============================================================
-- Smart Campus EMS — migration 007: covering index for the `latest` API
-- ------------------------------------------------------------
-- /api/monitoring.php?action=latest (polled every 60 s by each open
-- Monitoring tab) computes MAX(ts) per (device, channel) filtered by
-- site. The only indexes on ems_readings were PRIMARY(ts,device,channel)
-- and idx_dev_chan_ts(device,channel,ts) — neither leads with `site`,
-- so the subquery did a FULL index scan (~11.8 s on 2.8M rows as of
-- 2026-07-26, growing linearly with history).
--
-- This covering index (site, device, channel, ts) turns it into a
-- ~1 ms loose/skip scan that returns one row per (device, channel).
-- See docs/monitoring_data_strategy.md § "Performance fix".
--
-- Apply: mysql -u smartcampus -p smartcampus < sql/migrations/007_ems_indexes.sql
-- Idempotent: MySQL 8 has no ADD INDEX IF NOT EXISTS, so we guard via
-- information_schema. Safe to re-run.
-- ============================================================

SET NAMES utf8mb4;

SET @idx_exists := (
  SELECT COUNT(*) FROM information_schema.statistics
   WHERE table_schema = DATABASE()
     AND table_name   = 'ems_readings'
     AND index_name   = 'idx_site_dev_chan_ts'
);
SET @ddl := IF(@idx_exists = 0,
  'CREATE INDEX idx_site_dev_chan_ts ON ems_readings (site, device, channel, ts)',
  'SELECT ''idx_site_dev_chan_ts already exists — skipping'' AS msg');
PREPARE _stmt FROM @ddl;
EXECUTE _stmt;
DEALLOCATE PREPARE _stmt;
