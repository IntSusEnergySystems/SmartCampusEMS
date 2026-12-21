-- ============================================================
-- Smart Campus EMS — migration 032: daily operation statistics
-- ------------------------------------------------------------
-- One row per (device, local day) of figures computed once from the raw
-- telemetry: energy in/out on the AC side, conversion losses, standby drain,
-- the price paid / avoided, a 96-slot daily profile. First user: the B52
-- Sigenstack (its price-arbitrage strategy), shown on the Monitoring page
-- « B52 — Sigenstack » (includes/ems_stats.php, docs/ems_battery_stats.md).
--
-- Filled by bin/programme_cron.php (daily, 14:30) through ems_stats_update(),
-- by bin/ems_stats.php (backfill), and — for a missing recent day — by the
-- Monitoring API itself. Recomputing a day overwrites its row.
--
-- Apply: mysql -u smartcampus -p smartcampus < sql/migrations/032_ems_daily_stats.sql
-- Idempotent: CREATE TABLE IF NOT EXISTS.
-- ============================================================

SET NAMES utf8mb4;

CREATE TABLE IF NOT EXISTS ems_daily_stats (
  device      VARCHAR(40) NOT NULL,
  day         DATE        NOT NULL,            -- local (Europe/Brussels) calendar day
  site        VARCHAR(8)  NOT NULL,
  stats       JSON        NOT NULL,
  computed_at DATETIME    NOT NULL,            -- UTC
  PRIMARY KEY (device, day)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
